"""The memory's built-in model: BAAI's bge-small-en-v1.5 (MIT licence), run inside this process.

It is the backup for the model chosen on the Memory page (src/memory/service.py): Ollama is a
separate program and can be closed, a hosted model needs the internet, and this one needs neither.
The weights (67 MB, the quantised ONNX file Qdrant publishes) are put into the image when it is
built, by scripts/fetch_memory_model.py, at a fixed version whose checksums are verified there.
Nothing is ever downloaded while the app runs, and nothing is sent: onnxruntime reports its use to
Microsoft unless `NO_TELEMETRY` is set before it is imported.

The words are split the way BERT's uncased models are (`Vocabulary`): a small, fixed algorithm, so
it is written out here rather than taken from the `tokenizers` package, which would bring in eight
packages for downloading models. It was compared with that package on 1,389 of the desk's own
reports and decisions and 15 awkward strings: the same ids for every one (1 January 2027).
"""

from __future__ import annotations

import os
import threading
import unicodedata
from pathlib import Path

MODEL_FILE, VOCAB_FILE = "model_optimized.onnx", "vocab.txt"
MAX_TOKENS = 512  # the model's own limit; what is past it is not read
MAX_WORD_CHARS = 100
NO_TELEMETRY = "ORT_DISABLE_TELEMETRY"  # read by onnxruntime once, as it is loaded
THREADS = 2  # a lesson takes milliseconds: the trading loop keeps the processor

# The blocks BERT treats as Chinese characters, each its own word.
_CJK = (
    (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x20000, 0x2A6DF), (0x2A700, 0x2B73F),
    (0x2B740, 0x2B81F), (0x2B920, 0x2CEAF), (0xF900, 0xFAFF), (0x2F800, 0x2FA1F),
)  # fmt: skip


def _is_cjk(char: str) -> bool:
    point = ord(char)
    return any(low <= point <= high for low, high in _CJK)


def _is_punctuation(char: str) -> bool:
    return (char.isascii() and char.isprintable() and not char.isalnum() and char != " ") or (
        unicodedata.category(char).startswith("P")
    )


def words(text: str) -> list[str]:
    """BERT's uncased words: control characters dropped, accents and capitals taken off, each
    punctuation mark and Chinese character a word of its own."""
    kept: list[str] = []
    for char in text:
        control = unicodedata.category(char).startswith("C") and char not in "\t\n\r"
        if control or char == "\ufffd":
            continue
        if char.isspace():
            kept.append(" ")
        else:
            kept.append(f" {char} " if _is_cjk(char) else char)
    plain = "".join(
        c for c in unicodedata.normalize("NFD", "".join(kept)) if unicodedata.category(c) != "Mn"
    ).lower()
    return "".join(f" {c} " if _is_punctuation(c) else c for c in plain).split()


class Vocabulary:
    """The model's 30,522 word pieces, and a text as their ids."""

    def __init__(self, path: Path) -> None:
        pieces = path.read_text(encoding="utf-8").splitlines()
        self._ids = {piece: i for i, piece in enumerate(pieces)}
        self._unknown = self._ids["[UNK]"]
        self._start, self._end = self._ids["[CLS]"], self._ids["[SEP]"]

    def _pieces(self, word: str) -> list[int]:
        """The longest piece from the front, again and again; a word with a part that is in no
        piece is one unknown word."""
        if len(word) > MAX_WORD_CHARS:
            return [self._unknown]
        out: list[int] = []
        at = 0
        while at < len(word):
            for end in range(len(word), at, -1):
                found = self._ids.get(("##" if at else "") + word[at:end])
                if found is not None:
                    out.append(found)
                    at = end
                    break
            else:
                return [self._unknown]
        return out

    def encode(self, text: str) -> list[int]:
        ids = [i for word in words(text) for i in self._pieces(word)]
        return [self._start, *ids[: MAX_TOKENS - 2], self._end]


class BuiltInModel:
    """The model, loaded: a text in, a vector of 384 numbers of length 1 out."""

    def __init__(self, folder: Path) -> None:
        os.environ[NO_TELEMETRY] = "1"
        import onnxruntime

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = THREADS
        options.inter_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(
            str(folder / MODEL_FILE), options, providers=["CPUExecutionProvider"]
        )
        self._vocabulary = Vocabulary(folder / VOCAB_FILE)

    def encode(self, text: str) -> list[float]:
        import numpy as np

        ids = np.array([self._vocabulary.encode(text)], dtype=np.int64)
        (hidden, *_rest) = self._session.run(
            None,
            {
                "input_ids": ids,
                "attention_mask": np.ones_like(ids),
                "token_type_ids": np.zeros_like(ids),
            },
        )
        # bge reads a text from its first token, and its vectors are compared at length 1
        first = np.asarray(hidden[0][0], dtype=np.float64)
        return [float(x) for x in first / np.linalg.norm(first)]


def is_installed(folder: str) -> bool:
    """The model's files are where the image build puts them."""
    root = Path(folder)
    return bool(folder) and (root / MODEL_FILE).is_file() and (root / VOCAB_FILE).is_file()


# One model for the life of the process: loading it takes about a second.
_loaded: dict[str, BuiltInModel] = {}
_lock = threading.Lock()


def load(folder: str) -> BuiltInModel:
    with _lock:
        model = _loaded.get(folder)
        if model is None:
            model = _loaded[folder] = BuiltInModel(Path(folder))
        return model
