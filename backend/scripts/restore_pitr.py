"""Bring the database back to a moment: a base backup, replayed from the WAL archive to that time,
in a scratch directory with its own Postgres. The live cluster is never touched.

    python -m scripts.restore_pitr list
    python -m scripts.restore_pitr restore --to "2026-12-05 14:32" --into /tmp/pitr
    python -m scripts.restore_pitr restore --to "2026-12-05 14:32" --into /tmp/pitr --keep-running

`--to` is India time unless it carries an offset. The newest base backup that had finished by then
is unpacked into `--into` (which must not exist), a Postgres is started on it on `--port` (5544)
with the archive as its `restore_command` and `--to` as its recovery target, and once it has
replayed to that moment it is checked:

- the audit log's hash chain verifies end to end and its append-only trigger is in place;
- its newest entry is no later than the moment asked for;
- that entry is the one the live database has at the same sequence (the restored log is the live
  log's beginning, not another history).

Then it is stopped, unless `--keep-running` (connect with `psql -h <into> -p <port> -U postgres`).
Putting a restored directory in place of the live one is a deliberate step of its own
(docs/runbooks/pitr-restore.md).

Runs inside the backend container, as root (it starts the scratch Postgres as the postgres user):
`docker exec TradingOS-2.0 python -m scripts.restore_pitr list`.
"""

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy.engine import make_url

from src.core.config import get_settings
from src.data.pg_backup import PostgresBackupError
from src.data.wal_archive import (
    archive_span,
    choose_base_backup,
    list_base_backups,
    restore_command,
    verify_base_backup,
    verify_point_in_time,
)
from src.orchestration.backup_scheduler import BASE_BACKUP_DIR

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_PORT = 5544
RECOVERY_TIMEOUT_SECONDS = 1800


def parse_target(value: str) -> datetime:
    """`2026-12-05 14:32` (India time) or an ISO time with its own offset."""
    moment = datetime.fromisoformat(value.strip().replace(" ", "T", 1))
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=IST)


def _roots(args: argparse.Namespace) -> tuple[Path, Path]:
    settings = get_settings()
    base = args.base_root or Path(settings.postgres_backup_path) / BASE_BACKUP_DIR
    archive = args.archive or (
        Path(settings.wal_archive_path) if settings.wal_archive_path else None
    )
    if archive is None:
        raise PostgresBackupError(
            "WAL archiving is not configured here (WAL_ARCHIVE_PATH is empty)"
        )
    return base, archive


def _list(base: Path, archive: Path) -> int:
    span = archive_span(archive)
    backups = list_base_backups(base)
    print(f"Base backups in {base} (newest first):")
    if not backups:
        print("  none")
    for info in backups:
        finished = (
            info.finished_at.astimezone(IST).strftime("%d %b %Y %H:%M IST")
            if info.finished_at
            else "-"
        )
        print(
            f"  {info.backup_id}  {info.status:<10}  finished {finished}  "
            f"{info.size_bytes / 1e6:.1f} MB" + (f"  ({info.note})" if info.note else "")
        )
    print(f"WAL archive {archive}: {span.segments} segments, {span.size_bytes / 1e6:.1f} MB")
    oldest_ok = next((b for b in reversed(backups) if b.status == "ok"), None)
    if oldest_ok and oldest_ok.finished_at and span.newest_at:
        print(
            "Restorable to any moment from "
            f"{oldest_ok.finished_at.astimezone(IST):%d %b %Y %H:%M} to "
            f"{span.newest_at.astimezone(IST):%d %b %Y %H:%M} IST."
        )
    return 0


def _as_postgres(*command: str) -> subprocess.CompletedProcess[str]:
    # A fixed argv of Postgres's own tools and paths this script chose (no shell).
    return subprocess.run(  # nosec B603 B607
        ["runuser", "-u", "postgres", "--", *command], capture_output=True, text=True, check=False
    )


def _restore(args: argparse.Namespace, base: Path, archive: Path) -> int:
    target = parse_target(args.to)
    into: Path = args.into.resolve()
    if into.exists():
        raise PostgresBackupError(f"{into} already exists; give a directory that does not")
    chosen = choose_base_backup(list_base_backups(base), target)
    if chosen is None:
        raise PostgresBackupError(
            f"no base backup had finished by {target.astimezone(IST):%d %b %Y %H:%M} IST"
        )
    problems = verify_base_backup(chosen)
    if problems:
        raise PostgresBackupError(f"base backup {chosen.backup_id}: " + "; ".join(problems))
    span = archive_span(archive)
    if span.newest_at is None or span.newest_at < target:
        newest = (
            span.newest_at.astimezone(IST).strftime("%d %b %Y %H:%M") if span.newest_at else "-"
        )
        raise PostgresBackupError(
            f"the archive's newest segment came at {newest} IST, before the moment asked for"
        )

    print(f"Restoring base backup {chosen.backup_id} into {into}, to {target.isoformat()} ...")
    into.mkdir(parents=True)
    with tarfile.open(chosen.path / "base.tar.gz") as tar:
        tar.extractall(into, filter="data")
    (into / "recovery.signal").write_text("", encoding="utf-8")
    with (into / "postgresql.auto.conf").open("a", encoding="utf-8") as conf:
        conf.write(
            "\n# restore_pitr.py\n"
            f"restore_command = '{restore_command(archive)}'\n"
            f"recovery_target_time = '{target.isoformat()}'\n"
            "recovery_target_action = 'promote'\n"
            "archive_mode = off\n"
            f"port = {args.port}\n"
            "listen_addresses = ''\n"
            f"unix_socket_directories = '{into}'\n"
        )
    shutil.chown(into, "postgres", "postgres")
    for path in into.rglob("*"):
        shutil.chown(path, "postgres", "postgres")
    os.chmod(into, 0o700)

    started = _as_postgres(
        "pg_ctl", "-D", str(into), "-l", str(into / "restore.log"), "-w", "start"
    )
    if started.returncode != 0:
        raise PostgresBackupError(f"the scratch Postgres did not start: {started.stderr.strip()}")
    try:
        deadline = time.monotonic() + RECOVERY_TIMEOUT_SECONDS
        while True:
            state = _as_postgres(
                "psql",
                "-h",
                str(into),
                "-p",
                str(args.port),
                "-U",
                "postgres",
                "-tAc",
                "SELECT pg_is_in_recovery()",
            )
            if state.returncode == 0 and state.stdout.strip() == "f":
                break
            if state.returncode != 0 and "No such file" in state.stderr:
                log = (into / "restore.log").read_text(encoding="utf-8", errors="replace")
                raise PostgresBackupError("the scratch Postgres stopped:\n" + log[-2000:])
            if time.monotonic() > deadline:
                raise PostgresBackupError("recovery did not finish in time")
            time.sleep(2)

        database = make_url(get_settings().database_url).database or "postgres"
        restored_url = f"postgresql+asyncpg://postgres@/{database}?host={into}&port={args.port}"
        result = asyncio.run(
            verify_point_in_time(
                restored_url,
                target=target,
                live_url=None if args.no_live else get_settings().database_url,
            )
        )
    finally:
        if not args.keep_running:
            _as_postgres("pg_ctl", "-D", str(into), "-m", "fast", "-w", "stop")

    for line in result.lines:
        print(f"  {line}")
    if not result.ok:
        print("Restored, but it did not pass:", file=sys.stderr)
        for problem in result.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(
        f"Restored to {target.astimezone(IST):%d %b %Y %H:%M:%S} IST in {into}; every check passed."
    )
    if args.keep_running:
        print(f"Running: psql -h {into} -p {args.port} -U postgres {database}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--base-root", type=Path, help="the base backups folder (default: configured)"
    )
    parser.add_argument("--archive", type=Path, help="the WAL archive (default: configured)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="the base backups and what the archive covers")
    restore = commands.add_parser("restore", help="restore to a moment in a scratch directory")
    restore.add_argument("--to", required=True, help="the moment: '2026-12-05 14:32' (IST)")
    restore.add_argument("--into", required=True, type=Path, help="a directory that does not exist")
    restore.add_argument("--port", type=int, default=DEFAULT_PORT)
    restore.add_argument("--keep-running", action="store_true")
    restore.add_argument(
        "--no-live", action="store_true", help="skip the comparison with the live DB"
    )
    args = parser.parse_args(argv)
    try:
        base, archive = _roots(args)
        if args.command == "list":
            return _list(base, archive)
        return _restore(args, base, archive)
    except PostgresBackupError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
