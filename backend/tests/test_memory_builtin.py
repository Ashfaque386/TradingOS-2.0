"""The memory's built-in model and its place as the backup for the chosen one.

The real model runs here when its files are there (the test image and CI have them;
scripts/fetch_memory_model.py puts them anywhere else); the rest uses stand-ins with a switch, so
"Ollama is closed" and "Ollama is back" are one line each. Nothing here reaches a network.
"""

import asyncio
import hashlib
import os
import socket
import subprocess
import sys

import pytest
from qdrant_client import AsyncQdrantClient

from scripts import fetch_memory_model
from src.core.config import Settings
from src.memory import builtin_model
from src.memory import service as service_module
from src.memory.embeddings import (
    BUILT_IN,
    BUILT_IN_MODEL,
    BuiltInEmbeddings,
    EmbeddingError,
    build_embedding_provider,
    built_in_provider,
)
from src.memory.service import AgentMemory, MemoryService, MemoryUnavailableError
from src.memory.settings_store import EmbeddingChoice
from src.memory.store import QdrantMemoryStore, model_tag

FOLDER = Settings(_env_file=None).memory_builtin_model_dir
needs_model = pytest.mark.skipif(
    not builtin_model.is_installed(FOLDER), reason="the model's files are not here"
)
KIND = "organization"


class Words:
    """A model that answers while it is `on`, and counts what it was asked."""

    def __init__(self, name: str, dim: int) -> None:
        self.name, self.model, self.dim = name, "words", dim
        self.on = True
        self.slow = 0.0
        self.asked = 0

    async def embed(self, texts):
        self.asked += 1
        await asyncio.sleep(self.slow)
        if not self.on:
            raise EmbeddingError(f"{self.name}: connection failed: refused")
        rows = []
        for text in texts:
            row = [0.0] * self.dim
            for word in text.lower().split():
                row[hashlib.sha256(word.encode()).digest()[0] % self.dim] += 1.0
            rows.append(row)
        return rows


@pytest.fixture
def clock(monkeypatch):
    """The service's clock, moved by hand."""
    now = {"at": 1000.0}

    class Time:
        monotonic = staticmethod(lambda: now["at"])
        time = staticmethod(lambda: 1_800_000_000.0)

    monkeypatch.setattr(service_module, "time", Time)
    return now


@pytest.fixture
def both():
    """(service, chosen model, built-in stand-in), over one real in-process Qdrant."""
    ollama, built_in = Words("ollama", 64), Words(BUILT_IN, 32)
    store = QdrantMemoryStore(AsyncQdrantClient(":memory:"))
    service = MemoryService(Settings(_env_file=None), store=store, embedder=ollama, backup=built_in)
    return service, ollama, built_in


async def found(service, about):
    return [hit.text for _, hit in await service.query(about, kind=KIND, limit=3)]


# ---- the chosen model first, the built-in one when it does not answer ---------


async def test_while_the_chosen_model_answers_it_is_the_one_used(both):
    service, ollama, built_in = both
    await service.remember(KIND, "costs ate the gain")
    asked = built_in.asked
    assert await found(service, "costs gain") == ["costs ate the gain"]
    assert built_in.asked == asked  # the search was the chosen model's alone
    status = await service.status()
    assert status.available and status.backup_reason is None
    assert (status.embedding_provider, status.chosen_provider) == ("ollama", "ollama")


async def test_when_it_is_closed_the_built_in_model_keeps_and_finds_notes(both, clock):
    service, ollama, _ = both
    await service.remember(KIND, "costs ate the gain")
    ollama.on = False
    await service.remember(KIND, "stopped within minutes")
    nearest = await found(service, "stopped minutes")
    assert nearest == ["stopped within minutes", "costs ate the gain"]
    status = await service.status()
    assert status.available and status.reason is None
    assert (status.embedding_provider, status.chosen_provider) == (BUILT_IN, "ollama")
    assert "connection failed" in (status.backup_reason or "")
    assert next(c.count for c in status.collections if c.kind == KIND) == 2  # the complete copy


async def test_when_it_is_back_it_gets_the_notes_it_missed_and_is_used_again(both, clock):
    service, ollama, built_in = both
    ollama.on = False
    first = await service.remember(KIND, "costs ate the gain", {"day": "2026-12-30"})
    await service.remember(KIND, "stopped within minutes")
    ollama.on = True
    clock["at"] += service_module.RETRY_SECONDS + 1
    asked = built_in.asked
    hits = await service.query("costs gain", kind=KIND)
    assert hits[0][1].id == first and hits[0][1].payload["day"] == "2026-12-30"
    assert len(hits) == 2 and built_in.asked == asked
    own = service._resolve_store().for_model("ollama", "words")
    assert await own.count(KIND) == 2
    asked = ollama.asked
    await service.query("costs gain", kind=KIND)
    assert ollama.asked == asked + 1  # nothing left to catch up


async def test_a_model_that_did_not_answer_is_left_alone_for_a_minute(both, clock):
    service, ollama, _ = both
    ollama.on = False
    await service.remember(KIND, "one")
    asked = ollama.asked
    await service.remember(KIND, "two")
    await found(service, "one")
    assert ollama.asked == asked
    clock["at"] += service_module.RETRY_SECONDS + 1
    await found(service, "one")
    assert ollama.asked == asked + 1


async def test_a_model_that_is_too_slow_counts_as_not_answering(both, monkeypatch):
    service, ollama, _ = both
    monkeypatch.setattr(service_module, "ANSWER_SECONDS", 0.01)
    ollama.slow = 5
    await asyncio.wait_for(service.remember(KIND, "kept anyway"), timeout=2)
    assert await found(service, "kept anyway") == ["kept anyway"]
    assert "no answer" in ((await service.status()).backup_reason or "")


async def test_a_note_the_built_in_model_could_not_take_is_added_to_its_copy_later(both, clock):
    service, ollama, built_in = both
    built_in.on = False
    await service.remember(KIND, "only the chosen model kept this")
    built_in.on, ollama.on = True, False
    assert await found(service, "chosen model kept") == ["only the chosen model kept this"]


async def test_with_neither_the_reason_names_both(both):
    service, ollama, built_in = both
    ollama.on = built_in.on = False
    with pytest.raises(MemoryUnavailableError, match="ollama.*built-in"):
        await service.remember(KIND, "lost")
    with pytest.raises(MemoryUnavailableError):
        await service.query("lost")
    status = await service.status()
    assert not status.available and "ollama" in status.reason and "built-in" in status.reason


async def test_a_deleted_note_is_not_brought_back_by_the_other_copy(both, clock):
    service, _, _ = both
    note = await service.remember(KIND, "delete me")
    kept = await service.remember(KIND, "keep me")
    assert await service.forget(KIND, note) is True
    assert await service.forget(KIND, note) is False
    assert [hit.id for _, hit in await service.query("me", kind=KIND)] == [kept]


async def test_a_copy_that_no_longer_fits_its_model_does_not_stop_the_backup(both):
    service, ollama, _ = both
    await service.remember(KIND, "written at 64")
    ollama.dim = 48  # the same name, other vectors: a server's model was swapped
    await service.remember(KIND, "written at 48")
    assert set(await found(service, "written at")) == {"written at 64", "written at 48"}


async def test_two_models_never_share_a_collection(both):
    service, _, _ = both
    await service.remember(KIND, "one note")
    names = {c.name for c in (await service._store._client.get_collections()).collections}
    assert names == {
        "tradingos_memory_ollama-words_organization",
        "tradingos_memory_built-in-words_organization",
    }
    assert model_tag("ollama", "Nomic Embed/text:v1.5") == "ollama-nomic-embed-text-v1.5"


async def test_a_note_about_the_same_thing_takes_the_old_ones_place(both):
    service, _, _ = both
    first = await service.remember(KIND, "30 Dec, first version", key="daily-report/2026-12-30")
    second = await service.remember(KIND, "30 Dec, reviewed", key="daily-report/2026-12-30")
    assert first == second and await found(service, "30 Dec") == ["30 Dec, reviewed"]


async def test_each_model_has_its_own_floor(both, clock):
    service, ollama, _ = both
    await service.remember(KIND, "costs ate the gain")
    memory = AgentMemory(service, limit=3, min_score=0.0, built_in_min_score=0.999)
    assert len(await memory.recall("costs")) == 1
    ollama.on = False
    assert await memory.recall("costs") == []


# ---- which model is chosen ----------------------------------------------------


async def saved(provider: str, model: str) -> EmbeddingChoice:
    from datetime import UTC, datetime

    return EmbeddingChoice(provider, model, "test", datetime.now(UTC))


def installed(monkeypatch, tmp_path) -> Settings:
    for name in (builtin_model.MODEL_FILE, builtin_model.VOCAB_FILE):
        (tmp_path / name).write_bytes(b"x")
    return Settings(_env_file=None, memory_builtin_model_dir=str(tmp_path))


async def test_with_nothing_chosen_the_built_in_model_is_the_model(monkeypatch, tmp_path):
    service = MemoryService(installed(monkeypatch, tmp_path))
    models = await service._models()
    assert (models.chosen.name, models.chosen.model, models.backup) == (
        BUILT_IN, BUILT_IN_MODEL, None,
    )  # fmt: skip


async def test_a_chosen_model_gets_the_built_in_one_as_its_backup(monkeypatch, tmp_path):
    settings = installed(monkeypatch, tmp_path)
    service = MemoryService(settings, override_source=lambda: saved("ollama", "nomic-embed-text"))
    models = await service._models()
    assert (models.chosen.name, models.backup.name) == ("ollama", BUILT_IN)
    service = MemoryService(settings, override_source=lambda: saved(BUILT_IN, BUILT_IN_MODEL))
    models = await service._models()
    assert (models.chosen.name, models.backup) == (BUILT_IN, None)


async def test_a_chosen_model_that_is_not_set_up_leaves_the_work_to_the_backup(
    monkeypatch, tmp_path
):
    settings = installed(monkeypatch, tmp_path)
    service = MemoryService(settings, override_source=lambda: saved("openai", ""))
    models = await service._models()
    assert models.chosen is None and models.backup.name == BUILT_IN
    assert "MEMORY_EMBEDDING_MODEL is not set" in models.reason


def test_without_its_files_the_built_in_model_says_where_they_come_from(tmp_path):
    settings = Settings(
        _env_file=None,
        memory_builtin_model_dir=str(tmp_path),
        memory_embedding_provider=BUILT_IN,
    )
    provider, reason = build_embedding_provider(settings)
    assert provider is None and "fetch_memory_model" in reason


# ---- the real model -----------------------------------------------------------


def test_words_are_split_as_berts_uncased_models_split_them():
    assert builtin_model.words("Don\u2019t: Caf\u00e9 \u4e2d\u6587 a\u200bb\tX") == [
        "don", "\u2019", "t", ":", "cafe", "\u4e2d", "\u6587", "ab", "x",
    ]  # fmt: skip


@needs_model
def test_the_ids_are_the_reference_tokenizers():
    """Pinned from the `tokenizers` package, which agreed on 1,404 texts when this was written."""
    from pathlib import Path

    vocabulary = builtin_model.Vocabulary(Path(FOLDER) / builtin_model.VOCAB_FILE)
    assert vocabulary.encode("Costs ate the gain.") == PINNED_IDS
    assert vocabulary.encode("") == [101, 102]
    assert vocabulary.encode("x" * 101) == [101, 100, 102]  # one unknown word
    assert len(vocabulary.encode("word " * 900)) == builtin_model.MAX_TOKENS


PINNED_IDS = [101, 5366, 8823, 1996, 5114, 1012, 102]


@needs_model
async def test_it_finds_the_right_note_with_no_network(monkeypatch):
    def refused(*_a, **_k):
        raise AssertionError("the built-in model must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refused)
    model, why = built_in_provider(Settings(_env_file=None))
    assert why is None and isinstance(model, BuiltInEmbeddings)
    service = MemoryService(
        Settings(_env_file=None),
        store=QdrantMemoryStore(AsyncQdrantClient(":memory:")),
        embedder=model,
    )
    notes = [
        "23 Dec: 1 trade, net -754; stopped within 15 minutes, costs over half of its risk.",
        "30 Dec: 0 trades, 35 setups weighed; nearly all skipped on their odds.",
        "Gold prices rose as the Fed cut rates.",
    ]
    for note in notes:
        await service.remember(KIND, note)
    assert (await found(service, "Trades stopped out quickly, costs too high"))[0] == notes[0]
    assert (await found(service, "Days when nothing was traded"))[0] == notes[1]
    floor = Settings(_env_file=None).memory_builtin_recall_min_score
    recall = AgentMemory(service, limit=3, built_in_min_score=floor)
    assert (await recall.recall("How many setups were weighed?"))[0].text == notes[1]
    assert await recall.recall("Write a poem about the sea") == []


@needs_model
async def test_its_vectors_are_the_same_every_time_and_of_length_one():
    model, _ = built_in_provider(Settings(_env_file=None))
    (one,), (two,) = await model.embed(["the same note"]), await model.embed(["the same note"])
    assert one == two and len(one) == 384
    assert sum(x * x for x in one) == pytest.approx(1.0)


def test_the_library_is_told_to_send_nothing_before_it_is_loaded(tmp_path):
    # onnxruntime reports its use to Microsoft unless this is set as it is imported, which happens
    # once in a process: so a new process, with a stand-in that says what it saw.
    (tmp_path / "onnxruntime.py").write_text(
        "import os\nprint('seen:', os.environ.get('ORT_DISABLE_TELEMETRY'))\n", encoding="utf-8"
    )
    code = (
        "import pathlib; from src.memory.builtin_model import BuiltInModel\n"
        "try: BuiltInModel(pathlib.Path('.'))\n"
        "except AttributeError: pass\n"
    )
    env = {k: v for k, v in os.environ.items() if k != builtin_model.NO_TELEMETRY}
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), os.getcwd()])
    ran = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert ran.stdout.strip() == "seen: 1", ran.stderr


async def test_damaged_files_are_an_embedding_error_not_a_crash(monkeypatch, tmp_path):
    model, _ = built_in_provider(installed(monkeypatch, tmp_path))
    with pytest.raises(EmbeddingError, match="built-in"):
        await model.embed(["x"])


# ---- the download, while an image is built ------------------------------------


def test_a_file_with_another_checksum_is_refused_and_removed(monkeypatch, tmp_path):
    import io

    monkeypatch.setattr(
        fetch_memory_model.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"tampered")
    )
    with pytest.raises(SystemExit, match="checksum"):
        fetch_memory_model.fetch(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_right_files_are_kept_and_not_downloaded_twice(monkeypatch, tmp_path):
    import io

    asked = []

    def answer(request, **_):
        asked.append(request.full_url)
        return io.BytesIO(b"a model")

    monkeypatch.setattr(
        fetch_memory_model, "FILES", {"m.onnx": hashlib.sha256(b"a model").hexdigest()}
    )
    monkeypatch.setattr(fetch_memory_model.urllib.request, "urlopen", answer)
    assert fetch_memory_model.fetch(tmp_path) == ["m.onnx"]
    assert fetch_memory_model.fetch(tmp_path) == []
    assert len(asked) == 1 and fetch_memory_model.REVISION in asked[0]
