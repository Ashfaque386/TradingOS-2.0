"""Nightly snapshots of the agents' memory (Qdrant), kept beside the database backups.

Qdrant makes a snapshot of a collection on request (`POST /collections/{name}/snapshots`), which is
then downloaded here, into `<backups>/qdrant/<collection>/<snapshot>.snapshot`, and deleted from
Qdrant's own storage so it does not fill up there. The newest few per collection are kept. A
snapshot restores with Qdrant's own `PUT /collections/{name}/snapshots/recover` (or by uploading
it); docs/runbooks/postgres-restore.md says when that is worth doing.
"""

import os
from pathlib import Path

import httpx
import structlog

logger = structlog.get_logger(__name__)

SNAPSHOT_SUFFIX = ".snapshot"
PARTIAL_SUFFIX = ".partial"


class QdrantSnapshotError(Exception):
    pass


async def snapshot_collections(
    base_url: str,
    root: Path,
    *,
    keep_count: int,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[Path]:
    """Snapshots every collection and downloads each one. Returns the files written."""
    headers = {"api-key": api_key} if api_key else {}
    own = client is None
    http = client or httpx.AsyncClient(timeout=600.0)
    written: list[Path] = []
    try:
        listing = await http.get(f"{base_url.rstrip('/')}/collections", headers=headers)
        if listing.status_code != 200:
            raise QdrantSnapshotError(f"Qdrant answered {listing.status_code} for its collections")
        names = [c["name"] for c in listing.json()["result"]["collections"]]
        for name in names:
            written.append(await _snapshot_one(http, base_url, name, root, headers))
            prune_snapshots(root / name, keep_count=keep_count)
    except httpx.HTTPError as exc:
        raise QdrantSnapshotError(f"could not reach Qdrant: {type(exc).__name__}") from exc
    finally:
        if own:
            await http.aclose()
    logger.info("qdrant_snapshot.made", collections=len(written))
    return written


async def _snapshot_one(
    http: httpx.AsyncClient, base_url: str, name: str, root: Path, headers: dict[str, str]
) -> Path:
    base = f"{base_url.rstrip('/')}/collections/{name}/snapshots"
    made = await http.post(base, params={"wait": "true"}, headers=headers)
    if made.status_code != 200:
        raise QdrantSnapshotError(f"Qdrant did not snapshot {name} ({made.status_code})")
    snapshot = str(made.json()["result"]["name"])
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    file_name = snapshot if snapshot.endswith(SNAPSHOT_SUFFIX) else snapshot + SNAPSHOT_SUFFIX
    target = folder / file_name
    scratch = target.with_name(target.name + PARTIAL_SUFFIX)
    try:
        async with http.stream("GET", f"{base}/{snapshot}", headers=headers) as response:
            if response.status_code != 200:
                raise QdrantSnapshotError(
                    f"Qdrant did not hand over the snapshot of {name} ({response.status_code})"
                )
            with scratch.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    handle.write(chunk)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
        # Qdrant keeps its own copy until told otherwise; the one here is the backup.
        await http.delete(f"{base}/{snapshot}", headers=headers)
    return target


def prune_snapshots(folder: Path, *, keep_count: int) -> list[str]:
    """Keeps the newest `keep_count` snapshots of one collection (by modification time)."""
    if not folder.is_dir():
        return []
    snapshots = sorted(
        (p for p in folder.iterdir() if p.is_file() and p.name.endswith(SNAPSHOT_SUFFIX)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = []
    for old in snapshots[max(1, keep_count) :]:
        old.unlink()
        removed.append(old.name)
    return removed
