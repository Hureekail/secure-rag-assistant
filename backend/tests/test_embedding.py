"""The local embedding model: unit vectors, stable results, checked model files."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from exhibition_assistant.embedding import EmbeddingModelError, OnnxEmbedder

ACCLIMATISE = "After delivery, the crate acclimatises unopened for at least 24 hours."
LIGHTING = "Light on works on paper must not exceed 50 lux."


def test_vectors_have_the_model_size_and_unit_length(embedding_model: OnnxEmbedder) -> None:
    vectors = embedding_model.embed_passages([ACCLIMATISE, LIGHTING, ""])

    assert vectors.shape == (3, embedding_model.dimensions) == (3, 384)
    assert vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)


def test_a_text_gets_the_same_vector_alone_or_in_a_batch(embedding_model: OnnxEmbedder) -> None:
    texts = [LIGHTING, ACCLIMATISE * 5, "Kisten bleiben 24 Stunden geschlossen."]

    batch = embedding_model.embed_passages(texts)
    alone = np.vstack([embedding_model.embed_passages([text]) for text in reversed(texts)])

    assert np.allclose(batch, alone[::-1], atol=1e-6)


@pytest.mark.parametrize(
    "question",
    [
        "How long must a crate stay closed after it arrives?",
        "Wie lange bleibt eine Kiste nach der Ankunft geschlossen?",
        "Combien de temps une caisse reste-t-elle fermée après son arrivée ?",
        "Скільки часу ящик має залишатися закритим після прибуття?",
    ],
)
def test_a_question_in_any_language_is_closest_to_the_passage_that_answers_it(
    embedding_model: OnnxEmbedder, question: str
) -> None:
    passages = embedding_model.embed_passages([ACCLIMATISE, LIGHTING])
    query = embedding_model.embed_queries([question])[0]

    similarity = passages @ query

    assert similarity[0] > similarity[1]


def test_questions_and_passages_are_embedded_differently(embedding_model: OnnxEmbedder) -> None:
    query = embedding_model.embed_queries([LIGHTING])[0]
    passage = embedding_model.embed_passages([LIGHTING])[0]

    assert not np.allclose(query, passage)


def test_the_identity_pins_the_model_files(embedding_model: OnnxEmbedder) -> None:
    identity = embedding_model.identity()

    assert identity["model"].startswith("intfloat/multilingual-e5-small@")
    assert len(identity["sha256"]) == 64
    assert embedding_model.count_tokens(ACCLIMATISE) > 5


def test_onnx_runtime_loads_with_its_telemetry_switched_off() -> None:
    """The switch only works when it is set before ONNX Runtime is first imported."""
    script = """
import importlib.abc, os, sys
seen = []
class Watch(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "onnxruntime":
            seen.append(os.environ.get("ORT_DISABLE_TELEMETRY"))
sys.meta_path.insert(0, Watch())
import exhibition_assistant.embedding
print(seen[0])
"""
    environment = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], env=environment, capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "1"


def test_a_missing_model_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(EmbeddingModelError, match="make models"):
        OnnxEmbedder(tmp_path)


def test_a_model_file_that_differs_from_its_manifest_is_refused(tmp_path: Path) -> None:
    (tmp_path / "model.onnx").write_bytes(b"not the model")
    (tmp_path / "tokenizer.json").write_text("{}")
    manifest = {
        "name": "multilingual-e5-small",
        "repository": "intfloat/multilingual-e5-small",
        "revision": "0" * 40,
        "license": "MIT",
        "dimensions": 384,
        "files": {
            "model.onnx": {"source": "onnx/model.onnx", "sha256": "0" * 64},
            "tokenizer.json": {
                "source": "onnx/tokenizer.json",
                "sha256": hashlib.sha256(b"{}").hexdigest(),
            },
        },
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(EmbeddingModelError, match="does not match its manifest"):
        OnnxEmbedder(tmp_path)
