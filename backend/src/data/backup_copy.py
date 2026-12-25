"""Copies of everything worth keeping, in a folder that is not on this machine's disks alone.

The backups, the WAL archive and the encrypted credential stores all sit on the same machine as the
database. docker-compose.yml mounts a host folder at `backup_copy_path` (by default the user's
OneDrive folder `TradingOS-backups`, which OneDrive syncs to the cloud), and this keeps a copy of
each there:

    postgres/   the newest dumps and their manifests (each checked against its manifest's SHA-256
                after copying)
    base/       the newest base backups (each file checked against the base backup's manifest)
    wal/        the WAL archive, mirrored: what is pruned here is pruned there
    qdrant/     the agent-memory snapshots
    audit/      the audit log's archive
    secrets/    the encrypted credential stores (useless without SECRETS_ENCRYPTION_KEY, which is
                deliberately not copied: the key is the operator's to keep elsewhere)

Every file is written under a `.partial` name and renamed once complete, so the folder never holds
half a backup. Only finished backups are copied. It runs every few minutes; a pass with nothing new
reads the two folders and copies nothing. `copy-status.json` in the folder says when the last pass
finished and what it holds.
"""

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import structlog

from src.data.pg_backup import (
    DUMP_SUFFIX,
    MANIFEST_SUFFIX,
    dump_path,
    list_backups,
    load_manifest,
    manifest_path,
)
from src.data.wal_archive import PARTIAL_SUFFIX, list_base_backups

logger = structlog.get_logger(__name__)

STATUS_FILE = "copy-status.json"


@dataclass(frozen=True, slots=True)
class CopySources:
    postgres_root: Path
    base_root: Path
    wal_archive: Path | None
    qdrant_root: Path | None
    audit_archive: Path | None
    secrets_dir: Path | None


@dataclass
class CopyResult:
    copied: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_file(source: Path, target: Path, *, sha256: str | None = None) -> None:
    """Copies under a temporary name, checks the checksum when one is given, then renames."""
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(target.name + PARTIAL_SUFFIX)
    shutil.copyfile(source, scratch)
    if sha256 is not None and _sha256(scratch) != sha256:
        scratch.unlink(missing_ok=True)
        raise OSError(f"{target.name}: the copy does not match its checksum")
    os.replace(scratch, target)


def _same(source: Path, target: Path) -> bool:
    if not target.is_file():
        return False
    a, b = source.stat(), target.stat()
    return a.st_size == b.st_size and int(b.st_mtime) >= int(a.st_mtime)


def _mirror(
    source: Path | None,
    target: Path,
    result: CopyResult,
    label: str,
    *,
    include: Callable[[str], bool] = lambda name: not name.endswith(PARTIAL_SUFFIX),
) -> None:
    """Makes `target` hold the files of `source` (not its subfolders): new and changed ones copied,
    ones no longer there removed. A file that goes from `source` while this runs (pruned, or a WAL
    segment replaced by its gzipped copy) is treated as gone, not as a failure."""
    if source is None or not source.is_dir():
        return
    wanted = {p.name: p for p in source.iterdir() if p.is_file() and include(p.name)}
    for name, path in sorted(wanted.items()):
        try:
            if not _same(path, target / name):
                _copy_file(path, target / name)
                result.copied.append(f"{label}/{name}")
        except FileNotFoundError:
            if path.exists():
                raise
            del wanted[name]
    if target.is_dir():
        for stale in target.iterdir():
            if stale.is_file() and include(stale.name) and stale.name not in wanted:
                stale.unlink()
                result.removed.append(f"{label}/{stale.name}")


def _copy_dumps(source: Path, target: Path, keep: int, result: CopyResult) -> None:
    """The newest `keep` dumps of either place: one deleted here (Settings > Backups) keeps its copy
    until newer ones take its place."""
    here = {b.backup_id for b in list_backups(source) if b.status == "ok"}
    there = {b.backup_id for b in list_backups(target) if b.status == "ok"}
    kept = sorted(here | there, reverse=True)[:keep]
    names: set[str] = set()
    for backup_id in kept:
        dump, manifest = dump_path(source, backup_id), manifest_path(source, backup_id)
        names.update({dump.name, manifest.name})
        if backup_id not in here:
            continue
        if not _same(dump, target / dump.name):
            expected = load_manifest(source, backup_id).sha256
            _copy_file(dump, target / dump.name, sha256=expected)
            result.copied.append(f"postgres/{dump.name}")
        if not _same(manifest, target / manifest.name):
            _copy_file(manifest, target / manifest.name)
    if target.is_dir():
        for entry in target.iterdir():
            is_backup = entry.name.endswith(DUMP_SUFFIX) or entry.name.endswith(MANIFEST_SUFFIX)
            if entry.is_file() and is_backup and entry.name not in names:
                entry.unlink()
                result.removed.append(f"postgres/{entry.name}")


def _copy_base_backups(source: Path, target: Path, keep: int, result: CopyResult) -> None:
    kept = [b for b in list_base_backups(source) if b.status == "ok"][:keep]
    names = {b.path.name for b in kept}
    for info in kept:
        destination = target / info.path.name
        if destination.is_dir():
            continue
        scratch = target / (info.path.name + PARTIAL_SUFFIX)
        shutil.rmtree(scratch, ignore_errors=True)
        expected = info.manifest.files if info.manifest else {}
        for file in sorted(info.path.iterdir()):
            if file.is_file():
                sha = expected.get(file.name, {}).get("sha256")
                _copy_file(file, scratch / file.name, sha256=sha)
        os.replace(scratch, destination)
        result.copied.append(f"base/{info.path.name}")
    if target.is_dir():
        for entry in target.iterdir():
            if entry.is_dir() and entry.name not in names:
                shutil.rmtree(entry, ignore_errors=True)
                result.removed.append(f"base/{entry.name}")


def copy_off_machine(dest: Path, sources: CopySources, *, keep_count: int) -> CopyResult:
    """One pass. A part that fails is recorded in `problems` and the other parts still run."""
    result = CopyResult()
    if not dest.is_dir():
        result.problems.append(
            f"the copy folder {dest} is not there: the host folder is not mounted into the backend"
        )
        return result
    steps: list[tuple[str, Callable[[], None]]] = [
        (
            "database dumps",
            lambda: _copy_dumps(sources.postgres_root, dest / "postgres", keep_count, result),
        ),
        (
            "base backups",
            lambda: _copy_base_backups(sources.base_root, dest / "base", keep_count, result),
        ),
        ("WAL archive", lambda: _mirror(sources.wal_archive, dest / "wal", result, "wal")),
        ("agent memory", lambda: _mirror_tree(sources.qdrant_root, dest / "qdrant", result)),
        ("audit archive", lambda: _mirror(sources.audit_archive, dest / "audit", result, "audit")),
        (
            "credential stores",
            lambda: _mirror(
                sources.secrets_dir,
                dest / "secrets",
                result,
                "secrets",
                include=lambda name: name.endswith(".enc"),
            ),
        ),
    ]
    for label, step in steps:
        try:
            step()
        except OSError as exc:
            logger.exception("backup_copy.step_failed", step=label)
            result.problems.append(f"{label}: {exc}")
    status = {
        "finished_at": datetime.now(UTC).isoformat(),
        "copied": len(result.copied),
        "removed": len(result.removed),
        "problems": result.problems,
    }
    try:
        (dest / STATUS_FILE).write_text(json.dumps(status, indent=2), encoding="utf-8")
    except OSError as exc:
        result.problems.append(f"could not write {STATUS_FILE}: {exc}")
    return result


def _mirror_tree(source: Path | None, target: Path, result: CopyResult) -> None:
    """One level of subfolders (one per Qdrant collection), each mirrored."""
    if source is None or not source.is_dir():
        return
    present = {d.name for d in source.iterdir() if d.is_dir()}
    for name in sorted(present):
        _mirror(source / name, target / name, result, f"qdrant/{name}")
    if target.is_dir():
        for entry in target.iterdir():
            if entry.is_dir() and entry.name not in present:
                shutil.rmtree(entry, ignore_errors=True)
                result.removed.append(f"qdrant/{entry.name}")


@dataclass(frozen=True, slots=True)
class CopyStatus:
    configured: bool
    mounted: bool
    finished_at: datetime | None
    problems: list[str]


def read_copy_status(dest: Path | None) -> CopyStatus:
    if dest is None:
        return CopyStatus(False, False, None, [])
    if not dest.is_dir():
        return CopyStatus(True, False, None, [])
    try:
        raw = json.loads((dest / STATUS_FILE).read_text(encoding="utf-8"))
        return CopyStatus(
            True, True, datetime.fromisoformat(raw["finished_at"]), list(raw.get("problems", []))
        )
    except (OSError, ValueError, KeyError):
        return CopyStatus(True, True, None, [])
