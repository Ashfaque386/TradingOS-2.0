"""Copies off this machine (src/data/backup_copy.py), agent-memory snapshots
(src/data/qdrant_snapshot.py) and the encryption key's custody (src/security/key_custody.py).

The copy folder is a host folder mounted into the backend (OneDrive's TradingOS-backups by default);
here it is a temporary one.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data import backup_copy
from src.data.backup_copy import (
    STATUS_FILE,
    CopySources,
    copy_off_machine,
    read_copy_status,
)
from src.data.pg_backup import dump_path, manifest_path
from src.data.qdrant_snapshot import prune_snapshots, snapshot_collections
from src.models.audit_log import AuditLog
from src.models.engine_alert_event import EngineAlertEvent
from src.orchestration import backup_scheduler
from src.security.key_custody import CUSTODY_ALERT_PREFIX, key_fingerprint, sync_custody_alert


def _dump(root: Path, days_ago: int, content: bytes = b"a dump") -> str:
    backup_id = (datetime.now(UTC) - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ")
    root.mkdir(parents=True, exist_ok=True)
    dump_path(root, backup_id).write_bytes(content)
    manifest_path(root, backup_id).write_text(
        json.dumps(
            {
                "backup_id": backup_id,
                "created_at": "x",
                "dump_file": dump_path(root, backup_id).name,
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "alembic_revision": "r",
                "audit_tip_sequence": 1,
                "audit_tip_hash": "h",
                "tables": {},
                "toc_entries": 1,
                "toc_sha256": "t",
                "pg_dump_version": "16",
                "server_version": "16",
            }
        ),
        encoding="utf-8",
    )
    return backup_id


def _sources(tmp_path: Path) -> CopySources:
    for name in ("wal", "audit", "secrets"):
        (tmp_path / name).mkdir()
    (tmp_path / "wal" / "000000010000000000000002").write_bytes(b"segment")
    (tmp_path / "wal" / "000000010000000000000003.partial").write_bytes(b"half")
    (tmp_path / "audit" / "audit_log.ndjson").write_text('{"sequence": 1}\n', encoding="utf-8")
    (tmp_path / "secrets" / "broker_credentials.enc").write_bytes(b"sealed")
    (tmp_path / "secrets" / "not-a-store.txt").write_text("x", encoding="utf-8")
    return CopySources(
        postgres_root=tmp_path / "backups",
        base_root=tmp_path / "backups" / "base",
        wal_archive=tmp_path / "wal",
        qdrant_root=tmp_path / "backups" / "qdrant",
        audit_archive=tmp_path / "audit",
        secrets_dir=tmp_path / "secrets",
    )


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def test_a_pass_copies_what_is_finished_and_nothing_half_written(tmp_path):
    sources = _sources(tmp_path)
    ids = [_dump(sources.postgres_root, days) for days in (3, 2, 1)]
    dest = tmp_path / "onedrive"
    dest.mkdir()

    result = copy_off_machine(dest, sources, keep_count=2)

    assert result.problems == []
    assert _files(dest) == sorted(
        [
            STATUS_FILE,
            "audit/audit_log.ndjson",
            f"postgres/postgres-{ids[1]}.dump",
            f"postgres/postgres-{ids[1]}.manifest.json",
            f"postgres/postgres-{ids[2]}.dump",
            f"postgres/postgres-{ids[2]}.manifest.json",
            "secrets/broker_credentials.enc",
            "wal/000000010000000000000002",
        ]
    )
    status = read_copy_status(dest)
    assert status.mounted and status.finished_at is not None and status.problems == []


def test_a_second_pass_copies_nothing_new_and_follows_what_was_pruned(tmp_path):
    sources = _sources(tmp_path)
    _dump(sources.postgres_root, 2)
    dest = tmp_path / "onedrive"
    dest.mkdir()
    copy_off_machine(dest, sources, keep_count=2)

    assert copy_off_machine(dest, sources, keep_count=2).copied == []

    (sources.wal_archive / "000000010000000000000002").unlink()  # pruned here
    newer = _dump(sources.postgres_root, 0)
    again = copy_off_machine(dest, sources, keep_count=1)
    assert again.copied == [f"postgres/postgres-{newer}.dump"]
    assert "wal/000000010000000000000002" in again.removed
    assert len([f for f in _files(dest) if f.endswith(".dump")]) == 1


def test_a_segment_gzipped_while_the_copy_runs_is_skipped_not_a_failure(tmp_path, monkeypatch):
    """The container gzips the WAL archive's old plain segments in the background: one can be
    replaced by its .gz between the copy listing the folder and copying it."""
    sources = _sources(tmp_path)
    _dump(sources.postgres_root, 2)
    plain = sources.wal_archive / "000000010000000000000002"
    real_same = backup_copy._same

    def gzipped_meanwhile(source: Path, target: Path) -> bool:
        if source == plain:
            plain.unlink()
        return real_same(source, target)

    monkeypatch.setattr(backup_copy, "_same", gzipped_meanwhile)
    dest = tmp_path / "onedrive"
    dest.mkdir()

    result = copy_off_machine(dest, sources, keep_count=2)

    assert result.problems == []
    assert "wal/000000010000000000000002" not in result.copied
    assert not (dest / "wal" / "000000010000000000000002").exists()


def test_a_dump_that_does_not_match_its_manifest_is_not_left_in_the_folder(tmp_path):
    sources = _sources(tmp_path)
    backup_id = _dump(sources.postgres_root, 1)
    dump_path(sources.postgres_root, backup_id).write_bytes(b"changed after the manifest")
    dest = tmp_path / "onedrive"
    dest.mkdir()

    result = copy_off_machine(dest, sources, keep_count=2)

    assert result.problems and "does not match its checksum" in result.problems[0]
    assert not any(f.endswith(".dump") or f.endswith(".partial") for f in _files(dest))
    # The rest was still copied.
    assert "wal/000000010000000000000002" in result.copied


def test_a_folder_that_is_not_mounted_is_a_problem_not_a_crash(tmp_path):
    result = copy_off_machine(tmp_path / "missing", _sources(tmp_path), keep_count=2)

    assert result.problems and "not mounted" in result.problems[0]
    assert read_copy_status(tmp_path / "missing").mounted is False
    assert read_copy_status(None).configured is False


async def _open(db_session_factory) -> dict[str, str]:
    async with db_session_factory() as db:
        rows = (await db.execute(select(EngineAlertEvent))).scalars().all()
    return {row.key: row.title for row in rows if row.resolved_at is None}


async def test_the_copy_job_keeps_an_alert_open_until_a_pass_succeeds(
    db_session_factory, monkeypatch, tmp_path
):
    settings = get_settings()
    dest = tmp_path / "onedrive"
    monkeypatch.setattr(settings, "backup_copy_path", str(dest))
    monkeypatch.setattr(settings, "backup_copy_enabled", "on")
    monkeypatch.setattr(settings, "wal_archive_path", "")
    monkeypatch.setattr(settings, "audit_archive_path", str(tmp_path / "audit"))
    monkeypatch.setattr(settings, "secrets_store_path", str(tmp_path / "secrets" / "x.enc"))

    await backup_scheduler.run_backup_copy(db_session_factory, tmp_path / "backups")
    assert await _open(db_session_factory) == {
        "backup:copy:failed": "Backups are not being copied off this machine"
    }

    dest.mkdir()
    result = await backup_scheduler.run_backup_copy(db_session_factory, tmp_path / "backups")
    assert result is not None and result.problems == []
    assert await _open(db_session_factory) == {}

    monkeypatch.setattr(settings, "backup_copy_enabled", "off")
    assert await backup_scheduler.run_backup_copy(db_session_factory, tmp_path / "x") is None


# ---- Qdrant ----


async def test_each_collection_is_snapshotted_downloaded_and_removed_from_qdrant(tmp_path):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [{"name": "memories"}]}})
        if request.method == "POST":
            return httpx.Response(200, json={"result": {"name": "memories-1.snapshot"}})
        if request.method == "GET":
            return httpx.Response(200, content=b"snapshot bytes")
        return httpx.Response(200, json={"result": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        written = await snapshot_collections(
            "http://qdrant:6333", tmp_path, keep_count=3, client=client
        )

    assert [p.relative_to(tmp_path).as_posix() for p in written] == ["memories/memories-1.snapshot"]
    assert written[0].read_bytes() == b"snapshot bytes"
    assert calls == [
        "GET /collections",
        "POST /collections/memories/snapshots",
        "GET /collections/memories/snapshots/memories-1.snapshot",
        "DELETE /collections/memories/snapshots/memories-1.snapshot",
    ]


def test_only_the_newest_snapshots_are_kept(tmp_path):
    import os

    for index in range(4):
        path = tmp_path / f"s{index}.snapshot"
        path.write_bytes(b"x")
        os.utime(path, (1_000_000 + index, 1_000_000 + index))

    assert prune_snapshots(tmp_path, keep_count=2) == ["s1.snapshot", "s0.snapshot"]


# ---- the encryption key's custody ----


def test_a_key_is_named_by_a_fingerprint_that_does_not_reveal_it():
    key = Fernet.generate_key().decode()

    fingerprint = key_fingerprint(key)

    assert fingerprint is not None and len(fingerprint) == 16 and fingerprint not in key
    assert key_fingerprint(key) == fingerprint != key_fingerprint(Fernet.generate_key().decode())


async def _login(client, make_user, email="admin@example.com", role=Role.SYSTEM_ADMINISTRATOR):
    await make_user(email, "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_custody_is_asked_for_once_per_key_and_audited(
    client, make_user, db_session_factory, monkeypatch
):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())
    fingerprint = key_fingerprint()
    async with db_session_factory() as db:
        await sync_custody_alert(db)
    assert f"{CUSTODY_ALERT_PREFIX}:{fingerprint}" in await _open(db_session_factory)
    headers = await _login(client, make_user)

    before = (await client.get("/api/v1/system/encryption-key", headers=headers)).json()
    confirmed = await client.post("/api/v1/system/encryption-key/custody", headers=headers)
    again = await client.post("/api/v1/system/encryption-key/custody", headers=headers)

    assert before == {
        "configured": True,
        "fingerprint": fingerprint,
        "confirmed_by": None,
        "confirmed_at": None,
    }
    assert confirmed.status_code == 200
    assert confirmed.json()["confirmed_by"] == "admin@example.com"
    assert again.status_code == 409
    assert await _open(db_session_factory) == {}
    async with db_session_factory() as db:
        (entry,) = (
            await db.execute(
                select(AuditLog).where(AuditLog.action == "system.encryption_key_custody_confirmed")
            )
        ).scalars()
    assert entry.entity_id == fingerprint

    # A new key asks again.
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())
    async with db_session_factory() as db:
        await sync_custody_alert(db)
    assert f"{CUSTODY_ALERT_PREFIX}:{key_fingerprint()}" in await _open(db_session_factory)


@pytest.mark.parametrize("role", [Role.PORTFOLIO_MANAGER, Role.READ_ONLY_AUDITOR])
async def test_custody_is_for_administrators(client, make_user, role):
    headers = await _login(client, make_user, "someone@example.com", role)

    assert (await client.get("/api/v1/system/encryption-key", headers=headers)).status_code == 403
    assert (
        await client.post("/api/v1/system/encryption-key/custody", headers=headers)
    ).status_code == 403


async def test_without_a_key_there_is_nothing_to_confirm(client, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", None)
    headers = await _login(client, make_user)

    response = await client.post("/api/v1/system/encryption-key/custody", headers=headers)

    assert response.status_code == 409
