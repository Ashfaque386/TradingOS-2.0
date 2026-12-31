"""Qdrant-backed vector store for agent memory: one collection per memory kind
(`strategy`, `news`, `organization`, the split the old app used), cosine
distance, created lazily on first write once the embedding dimension is known.
Each model has its own set of collections (`for_model`): the vectors of two
models cannot be compared, even when they happen to be the same length.

The store never embeds anything -- it is handed vectors -- so it has no opinion
about providers, and tests can drive it with `AsyncQdrantClient(":memory:")`.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qm

MEMORY_KINDS = ("strategy", "news", "organization")
_COLLECTION_PREFIX = "tradingos_memory_"
_PAGE = 256


class MemoryStoreError(Exception):
    """The vector store rejected or could not complete an operation."""


class DimensionMismatchError(MemoryStoreError):
    """The collection was created for a different embedding dimension than the
    configured model produces (the model was changed). Vectors of different
    sizes cannot share a collection, and silently re-creating it would destroy
    what the agents have learned -- so this is reported, not resolved."""


@dataclass(frozen=True)
class MemoryHit:
    id: str
    score: float
    text: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class MemoryNote:
    id: str
    text: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class CollectionStats:
    kind: str
    exists: bool
    count: int
    dimension: int | None


def model_tag(provider: str, model: str) -> str:
    """A model as part of a collection's name: `ollama-nomic-embed-text`."""
    return re.sub(r"[^a-z0-9.]+", "-", f"{provider}-{model}".lower()).strip("-")


# Fixed and arbitrary: it only has to never change, or every stored memory's id
# would stop matching the id its own text hashes to.
_ID_NAMESPACE = uuid.UUID("5b0f8c1e-7a53-4a0e-9f3c-2d8e1a64b7c9")


def memory_id_for(kind: str, text: str) -> str:
    """The id a memory is stored under: derived from what it says, so saying the
    same thing twice is one memory, not two. (Random ids let every repeat of a
    run pile up another identical copy, and recall's top few hits became several
    copies of one past event instead of several different lessons.) Whitespace
    and letter case do not make a different lesson."""
    normalized = " ".join(text.split()).casefold()
    return str(uuid.uuid5(_ID_NAMESPACE, f"{kind}\n{normalized}"))


class QdrantMemoryStore:
    def __init__(self, client: AsyncQdrantClient, tag: str = "") -> None:
        self._client = client
        self._tag = tag

    def for_model(self, provider: str, model: str) -> QdrantMemoryStore:
        """The same server, with the collections that hold this model's vectors."""
        return QdrantMemoryStore(self._client, model_tag(provider, model))

    def _name(self, kind: str) -> str:
        return f"{_COLLECTION_PREFIX}{self._tag}_{kind}" if self._tag else _COLLECTION_PREFIX + kind

    @classmethod
    def from_url(cls, url: str, api_key: str | None = None) -> QdrantMemoryStore:
        return cls(AsyncQdrantClient(url=url, api_key=api_key, timeout=10))

    async def close(self) -> None:
        await self._client.close()

    async def _dimension(self, name: str) -> int | None:
        """The collection's vector size, or None if it does not exist."""
        if not await self._client.collection_exists(name):
            return None
        info = await self._client.get_collection(name)
        vectors = info.config.params.vectors
        if isinstance(vectors, qm.VectorParams):
            return int(vectors.size)
        raise MemoryStoreError(f"{name}: unexpected named-vector collection layout")

    async def ensure_collection(self, kind: str, dimension: int) -> None:
        name = self._name(kind)
        existing = await self._dimension(name)
        if existing is None:
            await self._client.create_collection(
                name,
                vectors_config=qm.VectorParams(size=dimension, distance=qm.Distance.COSINE),
            )
            return
        if existing != dimension:
            raise DimensionMismatchError(
                f"{kind} memory holds {existing}-dimension vectors but the configured "
                f"embedding model produces {dimension}. Switch back to the original "
                "model, or clear this memory collection to start over."
            )

    async def upsert(
        self,
        kind: str,
        *,
        memory_id: str,
        vector: list[float],
        text: str,
        payload: dict[str, Any],
    ) -> None:
        await self.ensure_collection(kind, len(vector))
        await self._client.upsert(
            self._name(kind),
            points=[qm.PointStruct(id=memory_id, vector=vector, payload={**payload, "text": text})],
        )

    async def search(
        self, kind: str, vector: list[float], limit: int, *, min_score: float | None = None
    ) -> list[MemoryHit]:
        """The `limit` nearest memories, best first. With `min_score`, only those at least
        that similar (cosine, so -1..1): fewer than `limit` -- or none -- is a normal answer."""
        name = self._name(kind)
        existing = await self._dimension(name)
        if existing is None:
            return []  # nothing written yet is an empty result, not an error
        if existing != len(vector):
            raise DimensionMismatchError(
                f"{kind} memory holds {existing}-dimension vectors but the query "
                f"embedding has {len(vector)}"
            )
        result = await self._client.query_points(
            name, query=vector, limit=limit, with_payload=True, score_threshold=min_score
        )
        hits: list[MemoryHit] = []
        for point in result.points:
            payload = dict(point.payload or {})
            text = str(payload.pop("text", ""))
            hits.append(
                MemoryHit(id=str(point.id), score=float(point.score), text=text, payload=payload)
            )
        return hits

    async def ids(self, kind: str) -> set[str]:
        """Every memory's id, or none when the collection does not exist."""
        name = self._name(kind)
        found: set[str] = set()
        if await self._dimension(name) is None:
            return found
        offset: Any = None
        while True:
            points, offset = await self._client.scroll(
                name, limit=_PAGE, offset=offset, with_payload=False, with_vectors=False
            )
            found.update(str(p.id) for p in points)
            if offset is None:
                return found

    async def notes(self, kind: str, ids: Sequence[str]) -> list[MemoryNote]:
        """What these memories say, without their vectors."""
        points = await self._client.retrieve(self._name(kind), ids=list(ids), with_payload=True)
        out = []
        for point in points:
            payload = dict(point.payload or {})
            out.append(MemoryNote(str(point.id), str(payload.pop("text", "")), payload))
        return out

    async def count(self, kind: str) -> int:
        name = self._name(kind)
        if await self._dimension(name) is None:
            return 0
        return (await self._client.count(name, exact=True)).count

    async def delete(self, kind: str, memory_id: str) -> bool:
        """Delete one memory from every model's collection, so no other copy brings it back;
        False if there was none."""
        deleted = False
        for found in (await self._client.get_collections()).collections:
            if not (found.name.startswith(_COLLECTION_PREFIX) and found.name.endswith(kind)):
                continue
            if await self._client.retrieve(found.name, ids=[memory_id], with_payload=False):
                await self._client.delete(
                    found.name, points_selector=qm.PointIdsList(points=[memory_id])
                )
                deleted = True
        return deleted

    async def stats(self) -> list[CollectionStats]:
        result: list[CollectionStats] = []
        for kind in MEMORY_KINDS:
            name = self._name(kind)
            dimension = await self._dimension(name)
            if dimension is None:
                result.append(CollectionStats(kind=kind, exists=False, count=0, dimension=None))
                continue
            counted = await self._client.count(name, exact=True)
            result.append(
                CollectionStats(kind=kind, exists=True, count=counted.count, dimension=dimension)
            )
        return result

    async def ping(self) -> None:
        """Raises if the server cannot be reached."""
        await self._client.get_collections()
