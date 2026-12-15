"""Local multilingual text embeddings (ADR-0009, ADR-0013).

multilingual-e5-small, dynamically quantised to int8, runs on CPU with ONNX Runtime; the
tokenizer is the Hugging Face ``tokenizers`` library. Nothing leaves the container, and no
PyTorch is installed. E5 models expect a "query: " or "passage: " prefix, and their sentence
vector is the mean of the token vectors, normalised to length 1, so cosine similarity is a dot
product.

Each text is embedded on its own, without padding. The int8 model quantises activations with
one range per call, so in a batch a text's vector would depend on its neighbours and on the
padding (cosine similarity down to 0.992 in a test); alone, the same text always gets the same
vector, at almost the same speed on a CPU.

The model files are checked against the SHA-256 digests in their manifest when they are loaded,
so a swapped or damaged file stops the process instead of silently changing the index.

ONNX Runtime reports usage to Microsoft unless ORT_DISABLE_TELEMETRY is set before the library
loads, on Linux and macOS alike. This module sets it, and it is the only place that imports
ONNX Runtime (a lint rule bans the import elsewhere). The images set it as well.

ONNX Runtime also writes its own warnings straight to stderr, as plain text, when it starts:
on some cloud VMs it warns that it cannot read a PCI bus ID. Every log line must be JSON, and
its log level can only be lowered once it has started, so stderr is closed while it starts and
its level is set to errors right after.
"""

import contextlib
import hashlib
import json
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray
from tokenizers import Tokenizer


@contextlib.contextmanager
def _native_stderr_closed() -> Iterator[None]:
    sys.stderr.flush()
    saved = os.dup(2)
    try:
        with open(os.devnull, "wb") as devnull:
            os.dup2(devnull.fileno(), 2)
        yield
    finally:
        os.dup2(saved, 2)
        os.close(saved)


os.environ["ORT_DISABLE_TELEMETRY"] = "1"
with _native_stderr_closed():
    import onnxruntime  # noqa: TID251 - must load after the switch above

    onnxruntime.disable_telemetry_events()
    onnxruntime.set_default_logger_severity(3)

MAX_TOKENS = 512
QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "

Vectors = NDArray[np.float32]


class EmbeddingModelError(RuntimeError):
    """The model files are missing or do not match their manifest."""


class Embedder(Protocol):
    """Turns text into unit-length vectors; one model for documents and questions."""

    @property
    def dimensions(self) -> int: ...

    def identity(self) -> dict[str, str]:
        """What the vectors depend on; part of the index version."""
        ...

    def embed_passages(self, texts: Sequence[str]) -> Vectors: ...

    def embed_queries(self, texts: Sequence[str]) -> Vectors: ...

    def count_tokens(self, text: str) -> int: ...


class OnnxEmbedder:
    """An E5 model exported to ONNX, read from a directory made by ``scripts/fetch_models.py``."""

    def __init__(self, model_dir: Path, *, threads: int = 2, verify: bool = True) -> None:
        manifest_path = model_dir / "manifest.json"
        if not manifest_path.is_file():
            msg = f"no embedding model in {model_dir} (run `make models`)"
            raise EmbeddingModelError(msg)
        manifest = json.loads(manifest_path.read_text())
        files = manifest["files"]
        if verify:
            for name, entry in files.items():
                if _sha256(model_dir / name) != entry["sha256"]:
                    msg = f"{model_dir / name} does not match its manifest"
                    raise EmbeddingModelError(msg)
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
        options.log_severity_level = 3
        self._session = onnxruntime.InferenceSession(
            str(model_dir / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {item.name for item in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self._dimensions = int(manifest["dimensions"])
        self._identity = {
            "model": f"{manifest['repository']}@{manifest['revision']}",
            "file": files["model.onnx"]["source"],
            "sha256": files["model.onnx"]["sha256"],
            "dimensions": str(self._dimensions),
            "pooling": "mean",
            "texts_per_call": "1",
        }

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def identity(self) -> dict[str, str]:
        return dict(self._identity)

    def embed_passages(self, texts: Sequence[str]) -> Vectors:
        return self._embed([PASSAGE_PREFIX + text for text in texts])

    def embed_queries(self, texts: Sequence[str]) -> Vectors:
        return self._embed([QUERY_PREFIX + text for text in texts])

    def count_tokens(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)

    def _embed(self, texts: Sequence[str]) -> Vectors:
        vectors = np.zeros((len(texts), self._dimensions), dtype=np.float32)
        for row, text in enumerate(texts):
            vectors[row] = self._embed_one(text)
        return vectors

    def _embed_one(self, text: str) -> Vectors:
        encoding = self._tokenizer.encode(text)
        ids = np.array([encoding.ids], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": np.ones_like(ids)}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = np.asarray(self._session.run(["last_hidden_state"], feeds)[0], dtype=np.float32)
        pooled = hidden[0].mean(axis=0)
        unit: Vectors = (pooled / max(float(np.linalg.norm(pooled)), 1e-12)).astype(np.float32)
        return unit


def _sha256(path: Path) -> str:
    if not path.is_file():
        msg = f"missing model file {path}"
        raise EmbeddingModelError(msg)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()
