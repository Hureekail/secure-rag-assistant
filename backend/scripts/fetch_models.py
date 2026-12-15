"""Download the pinned model files listed in models.toml and check their size and SHA-256.

Usage: python -I scripts/fetch_models.py [--manifest models.toml] [--dest models]

Standard library only, so the image build can run it before any dependency is installed. Files
that are already present with the right digest are kept. Each model directory also gets a
``manifest.json`` naming the exact source, which the embedder checks at startup.
"""

import argparse
import hashlib
import json
import os
import sys
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SOURCE_URL = "https://huggingface.co/{repository}/resolve/{revision}/{path}"
CHUNK_BYTES = 1 << 20
TIMEOUT_SECONDS = 60


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, target: Path, *, size: int, sha256: str) -> None:
    """Stream ``url`` into ``target``; the file appears only once size and digest match."""
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    received = 0
    request = urllib.request.Request(url, headers={"User-Agent": "model-fetch/1"})  # noqa: S310
    with (
        urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response,  # noqa: S310
        partial.open("wb") as stream,
    ):
        while chunk := response.read(CHUNK_BYTES):
            received += len(chunk)
            if received > size:
                break
            digest.update(chunk)
            stream.write(chunk)
    if received != size or digest.hexdigest() != sha256:
        partial.unlink(missing_ok=True)
        msg = (
            f"{url}: got {received} bytes with SHA-256 {digest.hexdigest()},"
            f" expected {size} bytes with {sha256}"
        )
        raise SystemExit(msg)
    os.replace(partial, target)


def fetch_model(model: dict[str, Any], dest: Path) -> None:
    directory = dest / model["name"]
    directory.mkdir(parents=True, exist_ok=True)
    for entry in model["files"]:
        target = directory / entry["save_as"]
        if target.is_file() and sha256_of(target) == entry["sha256"]:
            print(f"ok       {target}")
            continue
        url = SOURCE_URL.format(
            repository=model["repository"], revision=model["revision"], path=entry["path"]
        )
        print(f"fetching {url} ({entry['size'] / 1e6:.1f} MB)")
        download(url, target, size=entry["size"], sha256=entry["sha256"])
    manifest = {
        "name": model["name"],
        "repository": model["repository"],
        "revision": model["revision"],
        "license": model["license"],
        "dimensions": model["dimensions"],
        "files": {
            entry["save_as"]: {"source": entry["path"], "sha256": entry["sha256"]}
            for entry in model["files"]
        },
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=HERE.parent / "models.toml")
    parser.add_argument("--dest", type=Path, default=HERE.parent / "models")
    arguments = parser.parse_args(argv)
    with arguments.manifest.open("rb") as stream:
        manifest = tomllib.load(stream)
    fetch_model(manifest["embedding"], arguments.dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
