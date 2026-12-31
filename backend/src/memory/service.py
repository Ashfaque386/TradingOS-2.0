"""Agent long-term memory: the one object the API, the daily report and the CEO chat talk to. It
owns the models that turn a note into numbers and the Qdrant store, and is the single place that
decides whether memory is *available*: a Qdrant server that is configured and reachable, and a model
that answers. Otherwise every operation raises `MemoryUnavailableError` carrying a reason an
operator can act on; nothing is faked.

**Two models.** The one chosen in Settings (Ollama, a hosted one) is used whenever it answers. When
it does not, or takes longer than `ANSWER_SECONDS`, the built-in model (src/memory/builtin_model.py)
takes over by itself, and the chosen one is asked again a minute later. One model cannot search the
other's vectors, so every note is kept once for each: the built-in copy is written every time, and
what the chosen model missed is added to its copy before the next search with it (`_catch_up`).

`AgentMemory` below is what the agents use: it swallows every failure, because memory is an aid to
their words and never a reason for one to fail. It never decides a trade (rule 2).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Collection
from dataclasses import dataclass, field
from typing import Any

import structlog

from src.core.config import Settings, get_settings
from src.memory.embeddings import (
    BUILT_IN,
    EmbeddingError,
    EmbeddingProvider,
    build_embedding_provider,
    built_in_provider,
)
from src.memory.settings_store import EmbeddingChoice, OverrideSource
from src.memory.store import (
    MEMORY_KINDS,
    CollectionStats,
    MemoryHit,
    MemoryStoreError,
    QdrantMemoryStore,
    memory_id_for,
)

logger = structlog.get_logger(__name__)

MAX_TEXT_CHARS = 4000
MAX_QUERY_LIMIT = 20
LESSON_KIND = "organization"  # where the daily reports' lessons are kept
_PROBE_TTL_SECONDS = 60.0
ANSWER_SECONDS = 10.0  # a chosen model slower than this leaves the note to the built-in one
RETRY_SECONDS = 60.0  # how long a model that did not answer is left alone
_BATCH = 16


class MemoryUnavailableError(Exception):
    """Memory is not configured or not reachable; the message says why."""


class MemoryValidationError(Exception):
    """The caller's input was unusable (unknown kind, empty or oversize text)."""


@dataclass(frozen=True)
class MemoryStatus:
    available: bool
    reason: str | None
    qdrant_configured: bool
    qdrant_reachable: bool
    # the model in use now; `backup_reason` says why it is not the chosen one, when it is not
    embedding_provider: str | None
    embedding_model: str | None
    collections: list[CollectionStats] = field(default_factory=list)
    chosen_provider: str | None = None
    chosen_model: str | None = None
    backup_reason: str | None = None


@dataclass(frozen=True)
class _Models:
    """The chosen model and its backup (either may be missing), and why the chosen one is."""

    chosen: EmbeddingProvider | None
    backup: EmbeddingProvider | None
    reason: str | None = None

    def in_order(self) -> list[EmbeddingProvider]:
        return [m for m in (self.chosen, self.backup) if m is not None]


def _check_kind(kind: str) -> None:
    if kind not in MEMORY_KINDS:
        raise MemoryValidationError(
            f"unknown memory kind {kind!r} (one of: {', '.join(MEMORY_KINDS)})"
        )


def _check_text(text: str) -> str:
    cleaned = text.strip()
    if not cleaned:
        raise MemoryValidationError("text must not be empty")
    if len(cleaned) > MAX_TEXT_CHARS:
        raise MemoryValidationError(
            f"text is {len(cleaned)} characters; the limit is {MAX_TEXT_CHARS}"
        )
    return cleaned


class MemoryService:
    def __init__(
        self,
        settings: Settings,
        *,
        store: QdrantMemoryStore | None = None,
        embedder: EmbeddingProvider | None = None,
        backup: EmbeddingProvider | None = None,
        override_source: OverrideSource | None = None,
    ) -> None:
        self._settings = settings
        self._override_source = override_source
        self._store = store
        self._embedder = embedder
        self._backup = backup
        self._injected = store is not None or embedder is not None
        self._down: dict[tuple[str, str], tuple[float, str]] = {}
        self._probe_cache: dict[tuple[str, str], tuple[float, str | None]] = {}

    # -- resolution --------------------------------------------------------

    def _resolve_store(self) -> QdrantMemoryStore:
        if self._store is not None:
            return self._store
        if not self._settings.qdrant_url.strip():
            raise MemoryUnavailableError("QDRANT_URL is not set")
        self._store = QdrantMemoryStore.from_url(
            self._settings.qdrant_url.strip(), self._settings.qdrant_api_key
        )
        return self._store

    def bind_override_source(self, source: OverrideSource) -> None:
        """Where the operator's saved provider/model is read from. Rebound on
        each request by the API dependency, because the session factory it
        wraps is a per-app (and in tests, per-test) object."""
        self._override_source = source

    async def effective_choice(self) -> tuple[str, str, str, EmbeddingChoice | None]:
        """(provider, model, source, saved) -- the operator's saved choice
        (the `memory_settings` row) wins over the MEMORY_EMBEDDING_* env
        defaults. A database hiccup falls back to the env defaults rather than
        taking memory down."""
        saved: EmbeddingChoice | None = None
        if self._override_source is not None:
            try:
                saved = await self._override_source()
            except Exception as exc:  # noqa: BLE001 - see docstring
                logger.warning("memory.settings_unreadable", error=str(exc)[:200])
        if saved is not None:
            return saved.provider, saved.model, "database", saved
        provider = self._settings.memory_embedding_provider.strip()
        model = self._settings.memory_embedding_model.strip()
        return provider, model, "environment" if provider or model else "unset", None

    async def _models(self) -> _Models:
        # Rebuilt on every call (cheap: it only reads settings and the
        # credential store) unless one was injected, so adding an API key or
        # changing the provider in Settings takes effect without a restart.
        if self._embedder is not None:
            return _Models(self._embedder, self._backup)
        provider_name, model, _, _ = await self.effective_choice()
        effective = self._settings.model_copy(
            update={"memory_embedding_provider": provider_name, "memory_embedding_model": model}
        )
        built_in, _missing = built_in_provider(self._settings)
        if built_in is not None and provider_name.strip().lower() in ("", BUILT_IN):
            return _Models(built_in, None)  # nothing chosen, or this one: there is no other
        chosen, reason = build_embedding_provider(effective)
        return _Models(chosen, built_in, reason)

    async def _embed(
        self, provider: EmbeddingProvider, texts: list[str], *, has_backup: bool
    ) -> list[list[float]]:
        """The texts as this model's vectors. With a backup to turn to it gets `ANSWER_SECONDS`,
        and after a failure it is not asked again for `RETRY_SECONDS`."""
        if not has_backup:
            return await provider.embed(texts)
        key = (provider.name, provider.model)
        down = self._down.get(key)
        if down is not None and time.monotonic() < down[0]:
            raise EmbeddingError(down[1])
        try:
            vectors = await asyncio.wait_for(provider.embed(texts), timeout=ANSWER_SECONDS)
        except (EmbeddingError, TimeoutError) as exc:
            why = str(exc) or f"{provider.name}: no answer in {ANSWER_SECONDS:g} seconds"
            self._down[key] = (time.monotonic() + RETRY_SECONDS, why)
            logger.info("memory.backup_model_used", provider=provider.name, reason=why[:200])
            raise EmbeddingError(why) from exc
        self._down.pop(key, None)
        return vectors

    async def _catch_up(self, models: _Models, model: EmbeddingProvider, kind: str) -> int:
        """Notes the other model kept while this one did not answer, added to this one's copy. They
        carry the same ids in both, so a plain count says whether there are any."""
        other = models.backup if model is models.chosen else models.chosen
        if other is None:
            return 0
        store = self._resolve_store()
        mine, theirs = store.for_model(model.name, model.model), store.for_model(
            other.name, other.model
        )  # fmt: skip
        if await mine.count(kind) >= await theirs.count(kind):
            return 0
        missing = sorted(await theirs.ids(kind) - await mine.ids(kind))
        for i in range(0, len(missing), _BATCH):
            notes = await theirs.notes(kind, missing[i : i + _BATCH])
            vectors = await self._embed(
                model, [n.text for n in notes], has_backup=model is models.chosen
            )
            for note, vector in zip(notes, vectors, strict=True):
                await mine.upsert(
                    kind, memory_id=note.id, vector=vector, text=note.text, payload=note.payload
                )
        if missing:
            logger.info("memory.caught_up", provider=model.name, kind=kind, notes=len(missing))
        return len(missing)

    async def aclose(self) -> None:
        if self._store is not None and not self._injected:
            await self._store.close()
            self._store = None

    # -- status ------------------------------------------------------------

    async def _probe(self, model: EmbeddingProvider, *, has_backup: bool) -> str | None:
        """Resolving a provider only proves it is *configured*; whether the
        model actually embeds (an Ollama chat model answers 501, a mistyped
        model name 404s) is only known by asking it. One tiny request, cached
        for a minute so a panel refresh doesn't hammer a paid API."""
        key = (model.name, model.model)
        now = time.monotonic()
        cached = self._probe_cache.get(key)
        if cached is not None and now - cached[0] < _PROBE_TTL_SECONDS:
            return cached[1]
        try:
            await self._embed(model, ["status check"], has_backup=has_backup)
            error = None
        except EmbeddingError as exc:
            error = f"embedding failed: {exc}"
        self._probe_cache[key] = (now, error)
        return error

    async def _in_use(
        self, models: _Models
    ) -> tuple[EmbeddingProvider | None, str | None, str | None]:
        """The model that answers now, why it is the backup (when it is), and why there is none."""
        why = models.reason
        if models.chosen is not None:
            why = await self._probe(models.chosen, has_backup=models.backup is not None)
            if why is None:
                return models.chosen, None, None
        if models.backup is None:
            return None, None, why
        backup_error = await self._probe(models.backup, has_backup=False)
        if backup_error is None:
            return models.backup, why, None
        return None, None, f"{why}; {backup_error}"

    async def status(self) -> MemoryStatus:
        configured = bool(self._settings.qdrant_url.strip()) or self._store is not None
        reasons: list[str] = []
        models = await self._models()
        model, backup_reason, missing = await self._in_use(models)
        if missing:
            reasons.append(missing)

        reachable = False
        collections: list[CollectionStats] = []
        if not configured:
            reasons.insert(0, "QDRANT_URL is not set")
        else:
            try:
                store = self._resolve_store()
                await store.ping()
                reachable = True
                # the built-in copy is the complete one
                complete = models.backup or models.chosen
                if complete is not None:
                    store = store.for_model(complete.name, complete.model)
                collections = await store.stats()
            except (MemoryUnavailableError, MemoryStoreError) as exc:
                reasons.insert(0, f"vector store: {exc}")
            except Exception as exc:  # noqa: BLE001 - qdrant-client raises its own/httpx types
                reasons.insert(0, f"vector store unreachable: {type(exc).__name__}: {exc}")

        shown = model or models.chosen
        return MemoryStatus(
            available=not reasons,
            reason="; ".join(reasons) or None,
            qdrant_configured=configured,
            qdrant_reachable=reachable,
            embedding_provider=shown.name if shown else None,
            embedding_model=shown.model if shown else None,
            collections=collections,
            chosen_provider=models.chosen.name if models.chosen else None,
            chosen_model=models.chosen.model if models.chosen else None,
            backup_reason=backup_reason,
        )

    # -- operations --------------------------------------------------------

    async def remember(
        self,
        kind: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        *,
        key: str | None = None,
    ) -> str:
        """Keeps a note, once for each model that answers. `key`: what the note is about, so a later
        version of it takes its place; without one, a note is known by what it says."""
        _check_kind(kind)
        cleaned = _check_text(text)
        store = self._resolve_store()
        models = await self._models()
        # Deterministic: remembering the same thing again updates that memory
        # (its metadata and timestamp) instead of adding a duplicate.
        memory_id = memory_id_for(kind, key or cleaned)
        payload = {**(metadata or {}), "created_at": time.time()}
        problems = [models.reason] if models.reason and not models.in_order() else []
        kept = False
        for model in models.in_order():
            has_backup = model is models.chosen and models.backup is not None
            own = store.for_model(model.name, model.model)
            try:
                (vector,) = await self._embed(model, [cleaned], has_backup=has_backup)
                await self._in_store(
                    own.upsert(
                        kind, memory_id=memory_id, vector=vector, text=cleaned, payload=payload
                    )
                )
            except EmbeddingError as exc:
                problems.append(f"embedding failed: {exc}")
                continue
            except MemoryStoreError as exc:
                if not has_backup:
                    raise
                problems.append(str(exc))  # the backup's copy is still written
                continue
            kept = True
        if not kept:
            raise MemoryUnavailableError("; ".join(problems) or "no embedding provider")
        return memory_id

    async def query(
        self,
        text: str,
        *,
        kind: str | None = None,
        limit: int = 5,
        min_score: float | None = None,
        built_in_min_score: float | None = None,
    ) -> list[tuple[str, MemoryHit]]:
        """Similarity search; `kind=None` searches every collection and merges
        by score. Returns (kind, hit) pairs, best first. With `min_score`, hits less
        similar than that are left out (an empty list is a normal answer);
        `built_in_min_score` is the floor when the built-in model answers, whose scores sit
        elsewhere on the scale."""
        if kind is not None:
            _check_kind(kind)
        cleaned = _check_text(text)
        limit = max(1, min(limit, MAX_QUERY_LIMIT))
        store = self._resolve_store()
        kinds = (kind,) if kind else MEMORY_KINDS
        models = await self._models()
        problems = [models.reason] if models.reason and not models.in_order() else []
        for model in models.in_order():
            has_backup = model is models.chosen and models.backup is not None
            floor = min_score
            if model.name == BUILT_IN and built_in_min_score is not None:
                floor = built_in_min_score
            own = store.for_model(model.name, model.model)
            merged: list[tuple[str, MemoryHit]] = []
            try:
                (vector,) = await self._embed(model, [cleaned], has_backup=has_backup)
                for k in kinds:
                    await self._in_store(self._catch_up(models, model, k))
                    hits = await self._in_store(own.search(k, vector, limit, min_score=floor))
                    merged.extend((k, hit) for hit in hits)
            except EmbeddingError as exc:
                problems.append(f"embedding failed: {exc}")
                continue
            except MemoryStoreError as exc:
                if not has_backup:
                    raise
                logger.warning("memory.copy_unusable", provider=model.name, reason=str(exc)[:200])
                problems.append(str(exc))
                continue
            merged.sort(key=lambda pair: pair[1].score, reverse=True)
            return merged[:limit]
        raise MemoryUnavailableError("; ".join(problems) or "no embedding provider")

    @staticmethod
    async def _in_store[T](work: Awaitable[T]) -> T:
        """The store's own errors, and a model's, as they are; anything else (qdrant-client raises
        its own and httpx's) as "memory is unavailable"."""
        try:
            return await work
        except (MemoryStoreError, EmbeddingError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise MemoryUnavailableError(f"vector store: {type(exc).__name__}: {exc}") from exc

    async def forget(self, kind: str, memory_id: str) -> bool:
        _check_kind(kind)
        return await self._in_store(self._resolve_store().delete(kind, memory_id))


class AgentMemory:
    """What an agent looks up before it writes. Every failure is swallowed: it then writes with
    less in front of it rather than not at all."""

    def __init__(
        self,
        service: MemoryService,
        *,
        limit: int,
        min_score: float | None = None,
        built_in_min_score: float | None = None,
    ) -> None:
        self._service = service
        self._limit = limit
        self._min_score = min_score
        self._built_in_min_score = built_in_min_score

    async def recall(
        self, about: str, *, kind: str = LESSON_KIND, leave_out: Collection[str] = ()
    ) -> list[MemoryHit]:
        """The notes closest to `about`, best first, without those of the days in `leave_out`; none
        is a normal answer."""
        if self._limit <= 0 or not about.strip():
            return []
        try:
            hits = await self._service.query(
                about.strip()[:MAX_TEXT_CHARS],
                kind=kind,
                limit=self._limit + len(leave_out),
                min_score=self._min_score,
                built_in_min_score=self._built_in_min_score,
            )
        except Exception as exc:  # noqa: BLE001 - see class docstring
            logger.info("memory.recall_skipped", reason=str(exc)[:200])
            return []
        if not hits and self._min_score is not None:
            logger.info("memory.recall_none_above_floor", min_score=self._min_score)
        return [hit for _, hit in hits if hit.payload.get("day") not in leave_out][: self._limit]


_service: MemoryService | None = None


def get_memory_service() -> MemoryService:
    """Process-wide service, so there is one Qdrant client. Used as a FastAPI
    dependency, which tests override with `app.dependency_overrides`."""
    global _service
    if _service is None:
        _service = MemoryService(get_settings())
    return _service


def get_agent_memory() -> AgentMemory:
    settings = get_settings()

    def floor(value: float) -> float | None:
        # -1 is the documented "no floor": nothing is less similar than that.
        return None if value <= -1.0 else value

    return AgentMemory(
        get_memory_service(),
        limit=settings.memory_recall_limit,
        min_score=floor(settings.memory_recall_min_score),
        built_in_min_score=floor(settings.memory_builtin_recall_min_score),
    )
