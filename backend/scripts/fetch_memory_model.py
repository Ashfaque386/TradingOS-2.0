"""Downloads the memory's built-in model (src/memory/builtin_model.py) into a folder.

    python scripts/fetch_memory_model.py /app/models/bge-small-en-v1.5

Run while an image is built (Dockerfile, deploy/test/Dockerfile) and in CI; the app itself never
downloads anything. One fixed version of BAAI's bge-small-en-v1.5 (MIT licence), as Qdrant publishes
it for ONNX: a file whose checksum is not the one below is refused and removed. Files already there
and right are kept. Standard library only, so it runs before the app's packages are installed.
"""

import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

REPOSITORY = "qdrant/bge-small-en-v1.5-onnx-q"
REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
FILES = {
    "model_optimized.onnx": "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431",
    "vocab.txt": "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
}
TIMEOUT_SECONDS = 120


def checksum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fetch(folder: Path) -> list[str]:
    """The files into `folder`, each checked; the names of those that were downloaded."""
    folder.mkdir(parents=True, exist_ok=True)
    done = []
    for name, expected in FILES.items():
        target = folder / name
        if target.is_file() and checksum(target) == expected:
            continue
        url = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}"
        part = folder / f"{name}.part"
        request = urllib.request.Request(url, headers={"User-Agent": "model-fetch/1.0"})  # noqa: S310
        with part.open("wb") as f:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310  # nosec B310
                shutil.copyfileobj(answer, f)
        found = checksum(part)
        if found != expected:
            part.unlink()
            raise SystemExit(f"{name}: the checksum is {found}, not {expected}. Not kept.")
        part.replace(target)
        done.append(name)
    return done


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    got = fetch(Path(sys.argv[1]))
    print(f"memory model: {', '.join(got) if got else 'already there'}")
