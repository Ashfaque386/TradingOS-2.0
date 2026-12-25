"""Deleting backups from Settings > Backups (src/data/backup_deletion.py): the newest three usable
ones of each kind are out of reach, an unfinished one may still be running, and nothing else in the
folder can be named. The copies in the OneDrive folder stay."""

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data.backup_copy import CopySources, copy_off_machine
from src.data.backup_deletion import DeletionRefused, delete_older, delete_one
from src.data.pg_backup import PostgresBackupManifest, _sha256_of, dump_path, manifest_path
from src.models.audit_log import AuditLog

PASSWORD = "supersecret1"
NOW = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)


def _database(root: Path, days_ago: float, *, finished: bool = True, now: datetime = NOW) -> str:
    backup_id = (now - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ")
    root.mkdir(parents=True, exist_ok=True)
    dump = dump_path(root, backup_id)
    dump.write_bytes(b"dump " + backup_id.encode())
    if finished:
        manifest = PostgresBackupManifest(
            backup_id=backup_id,
            created_at="x",
            dump_file=dump.name,
            size_bytes=dump.stat().st_size,
            sha256=_sha256_of(dump),
            alembic_revision="a",
            audit_tip_sequence=1,
            audit_tip_hash="h",
            tables={},
            toc_entries=1,
            toc_sha256="t",
            pg_dump_version="16",
            server_version="16",
        )
        manifest_path(root, backup_id).write_text(json.dumps(asdict(manifest)), encoding="utf-8")
    return backup_id


def _lake(root: Path, days_ago: float, *, finished: bool = True, now: datetime = NOW) -> str:
    backup_id = (now - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%S%fZ")
    folder = root / backup_id / "daily"
    folder.mkdir(parents=True)
    (folder / "a.parquet").write_bytes(b"x" * 100)
    if finished:
        files = [{"relative_path": "a.parquet", "sha256": "1", "row_count": 5, "size_bytes": 100}]
        (root / backup_id / "manifest.json").write_text(
            json.dumps({"files": files}), encoding="utf-8"
        )
    return backup_id


MAKE = {"postgres": _database, "lake": _lake}


@pytest.mark.parametrize("kind", ["postgres", "lake"])
def test_the_newest_three_usable_backups_cannot_be_deleted(tmp_path, kind):
    make = MAKE[kind]
    unfinished = make(tmp_path, 1.5, finished=False)
    kept = [make(tmp_path, n) for n in (2, 3, 4)]
    old = make(tmp_path, 5)

    for backup_id in kept:
        with pytest.raises(DeletionRefused, match="newest 3 .* backups are always kept"):
            delete_one(kind, tmp_path, backup_id, now=NOW)
    assert delete_one(kind, tmp_path, old, now=NOW).ids == [old]
    # An unfinished one is not a backup: it does not count towards the three, and can go.
    assert delete_one(kind, tmp_path, unfinished, now=NOW).ids == [unfinished]
    names = " ".join(p.name for p in tmp_path.iterdir())
    assert all(b in names for b in kept) and old not in names and unfinished not in names


@pytest.mark.parametrize("kind", ["postgres", "lake"])
def test_an_unfinished_backup_of_today_may_be_the_one_being_written(tmp_path, kind):
    running = MAKE[kind](tmp_path, 0.1, finished=False)

    with pytest.raises(DeletionRefused, match="may still be running"):
        delete_one(kind, tmp_path, running, now=NOW)


@pytest.mark.parametrize("kind", ["postgres", "lake"])
def test_older_than_the_newest_few_deletes_the_rest_and_says_how_much_was_freed(tmp_path, kind):
    make = MAKE[kind]
    kept = [make(tmp_path, n) for n in (1, 2, 3, 4)]
    old = [make(tmp_path, n) for n in (5, 6)] + [make(tmp_path, 7, finished=False)]

    deleted = delete_older(kind, tmp_path, keep=4, now=NOW)

    assert deleted.ids == old and deleted.freed_bytes > 0
    names = " ".join(p.name for p in tmp_path.iterdir())
    assert all(b in names for b in kept) and not any(b in names for b in old)
    assert delete_older(kind, tmp_path, keep=4, now=NOW).ids == []


@pytest.mark.parametrize("keep", [0, 1, 2])
def test_fewer_than_three_cannot_be_asked_for(tmp_path, keep):
    with pytest.raises(DeletionRefused, match="Keep at least 3"):
        delete_older("postgres", tmp_path, keep=keep, now=NOW)


@pytest.mark.parametrize("name", ["base", "..", "../secrets", "broker_recordings", "x"])
def test_only_a_backup_in_the_folder_can_be_named(tmp_path, name):
    for n in range(5):
        _database(tmp_path, n + 1)
    (tmp_path / "base").mkdir()

    for kind in ("postgres", "lake"):
        with pytest.raises(DeletionRefused, match="There is no"):
            delete_one(kind, tmp_path, name, now=NOW)
    assert (tmp_path / "base").is_dir()


def test_a_backup_deleted_here_keeps_its_copy_until_newer_ones_take_its_place(tmp_path):
    here, onedrive = tmp_path / "pg", tmp_path / "onedrive"
    onedrive.mkdir()
    sources = CopySources(here, here / "base", None, None, None, None)
    ids = [_database(here, n) for n in (1, 2, 3, 4, 5)]
    copy_off_machine(onedrive, sources, keep_count=5)

    delete_one("postgres", here, ids[3], now=NOW)
    again = copy_off_machine(onedrive, sources, keep_count=5)

    copies = {p.name for p in (onedrive / "postgres").iterdir() if p.suffix == ".dump"}
    assert copies == {f"postgres-{i}.dump" for i in ids} and again.removed == []
    newest = _database(here, 0)
    copy_off_machine(onedrive, sources, keep_count=5)
    copies = {p.name for p in (onedrive / "postgres").iterdir() if p.suffix == ".dump"}
    assert copies == {f"postgres-{i}.dump" for i in [newest, *ids[:4]]}


# ---- the routes ----


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "postgres_backup_path", str(tmp_path / "pg"))
    monkeypatch.setattr(get_settings(), "data_lake_backup_path", str(tmp_path / "lake"))
    return tmp_path / "pg", tmp_path / "lake"


async def _login(client, make_user, role) -> dict[str, str]:
    await make_user(f"{role.value}@example.com", PASSWORD, role)
    resp = await client.post(
        "/api/v1/auth/login", json={"email": f"{role.value}@example.com", "password": PASSWORD}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_deleting_a_backup_is_audited_and_a_repeat_is_a_404(
    client, make_user, folders, db_session_factory
):
    admin = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR)
    now = datetime.now(UTC)
    ids = [_database(folders[0], n, now=now) for n in (1, 2, 3, 4)]
    path = f"/api/v1/system/backups/postgres/{ids[3]}"

    deleted = await client.delete(path, headers=admin)
    repeat = await client.delete(path, headers=admin)
    protected = await client.delete(f"/api/v1/system/backups/postgres/{ids[0]}", headers=admin)

    assert deleted.status_code == 200 and deleted.json()["deleted"] == [ids[3]]
    assert (repeat.status_code, protected.status_code) == (404, 409)
    async with db_session_factory() as db:
        [entry] = (
            await db.execute(select(AuditLog).where(AuditLog.action == "backup.deleted"))
        ).scalars()
    assert entry.entity_id == ids[3] and entry.details["ids"] == [ids[3]]


async def test_deleting_the_older_ones_of_a_kind(client, make_user, folders, db_session_factory):
    admin = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR)
    now = datetime.now(UTC)
    ids = [_lake(folders[1], n, now=now) for n in (1, 2, 3, 4, 5)]
    path = "/api/v1/system/backups/lake/prune"

    too_few = await client.post(path, json={"keep": 2}, headers=admin)
    done = await client.post(path, json={"keep": 3}, headers=admin)

    assert too_few.status_code == 422 and "Keep at least 3" in too_few.json()["detail"]
    assert done.status_code == 200 and done.json()["deleted"] == ids[3:]
    async with db_session_factory() as db:
        [entry] = (
            await db.execute(select(AuditLog).where(AuditLog.action == "backup.deleted"))
        ).scalars()
    assert entry.entity_id == "2 backups" and entry.details["kept_newest"] == 3


async def test_only_an_administrator_deletes_backups(client, make_user, folders):
    risk = await _login(client, make_user, Role.RISK_MANAGER)
    old = _database(folders[0], 9)

    one = await client.delete(f"/api/v1/system/backups/postgres/{old}", headers=risk)
    older = await client.post(
        "/api/v1/system/backups/postgres/prune", json={"keep": 3}, headers=risk
    )

    assert (one.status_code, older.status_code) == (403, 403)
