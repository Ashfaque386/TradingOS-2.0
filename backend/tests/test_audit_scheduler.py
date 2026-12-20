"""The audit archive's two jobs report how they went on a gauge that two alert rules read
(observability/prometheus/alert_rules.yml), and a sweep that repairs a torn write records it.

From 2026-11-20 to 2026-12-03 a torn write left the live archive unreadable; both jobs failed on
every run and nothing but the backend log showed it.
"""

from pathlib import Path

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select

from src.audit import archive
from src.audit.archive import run_archival_sweep
from src.audit.service import write_audit_entry
from src.models.audit_log import AuditLog
from src.orchestration.audit_scheduler import run_archival_sweep_job, run_divergence_check_job


@pytest.fixture(autouse=True)
def _archive_without_the_append_only_attribute(monkeypatch):
    """These tests tamper with the archive file to make a job fail or repair it. Where `chattr +a`
    works (as root with CAP_LINUX_IMMUTABLE) the kernel would refuse the tampering itself, so the
    file is created as on a host without the attribute -- the documented common case
    (src/audit/archive.py). The attribute's own behaviour is tested in test_audit_archive.py."""
    monkeypatch.setattr(archive, "_try_make_append_only", lambda _path: False)


def _failing(job: str) -> float | None:
    return REGISTRY.get_sample_value("tradingos_audit_archive_failing", {"job": job})


async def _one_entry_archived(db_session_factory, tmp_path: Path) -> Path:
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)
    return tmp_path / "audit_log.ndjson"


async def test_a_sweep_that_fails_sets_the_gauge_and_one_that_succeeds_clears_it(
    db_session_factory, tmp_path
):
    path = await _one_entry_archived(db_session_factory, tmp_path)
    with path.open("ab") as f:
        f.write(b"not an entry\n")

    with pytest.raises(ValueError):
        await run_archival_sweep_job(db_session_factory, tmp_path)
    assert _failing("sweep") == 1

    path.write_bytes(path.read_bytes().removesuffix(b"not an entry\n"))
    await run_archival_sweep_job(db_session_factory, tmp_path)
    assert _failing("sweep") == 0


async def test_a_sweep_that_repairs_a_torn_tail_writes_it_to_the_audit_log(
    db_session_factory, tmp_path
):
    path = await _one_entry_archived(db_session_factory, tmp_path)
    with path.open("ab") as f:
        f.write(b"\x00" * 40)

    await run_archival_sweep_job(db_session_factory, tmp_path)

    async with db_session_factory() as db:
        rows = (
            (
                await db.execute(
                    select(AuditLog).where(AuditLog.action == "audit.archive_torn_tail_repaired")
                )
            )
            .scalars()
            .all()
        )
    assert [(r.actor, r.details) for r in rows] == [("system", {"bytes_removed": 40})]
    assert b"\x00" not in path.read_bytes()
    assert _failing("sweep") == 0


async def test_the_divergence_check_sets_the_gauge_when_it_finds_a_difference_or_cannot_run(
    db_session_factory, tmp_path
):
    path = await _one_entry_archived(db_session_factory, tmp_path)
    await run_divergence_check_job(db_session_factory, tmp_path)
    assert _failing("divergence") == 0

    original = path.read_bytes()
    path.write_bytes(original.replace(b'"actor": "alice"', b'"actor": "mallory"'))
    await run_divergence_check_job(db_session_factory, tmp_path)
    assert _failing("divergence") == 1

    path.write_bytes(original)
    await run_divergence_check_job(db_session_factory, tmp_path)
    assert _failing("divergence") == 0

    path.write_bytes(original + b"not an entry\n")
    with pytest.raises(ValueError):
        await run_divergence_check_job(db_session_factory, tmp_path)
    assert _failing("divergence") == 1


async def _open_alerts(db_session_factory) -> list[tuple[str, str, str]]:
    from src.models.engine_alert_event import EngineAlertEvent

    async with db_session_factory() as db:
        rows = (
            await db.execute(
                select(EngineAlertEvent)
                .where(EngineAlertEvent.resolved_at.is_(None))
                .order_by(EngineAlertEvent.key)
            )
        ).scalars()
        return [(r.key, r.kind, r.severity) for r in rows]


@pytest.fixture
def sent(monkeypatch):
    from src.orchestration import engine_alerts

    titles: list[str] = []

    async def fake_notify(level, *, title, body, details=None):
        titles.append(title)
        return []

    monkeypatch.setattr(engine_alerts, "notify", fake_notify)
    return titles


async def test_each_failing_archive_job_is_an_alert_until_it_runs_clean(
    db_session_factory, tmp_path, sent
):
    from src.orchestration.engine_alerts import wait_for_announcements

    path = await _one_entry_archived(db_session_factory, tmp_path)
    original = path.read_bytes()
    path.write_bytes(original + b"not an entry\n")
    with pytest.raises(ValueError):
        await run_archival_sweep_job(db_session_factory, tmp_path)
    with pytest.raises(ValueError):
        await run_divergence_check_job(db_session_factory, tmp_path)
    assert await _open_alerts(db_session_factory) == [
        ("audit_archive:divergence:check", "audit_archive_check_failing", "critical"),
        ("audit_archive:sweep", "audit_archive_sweep_failing", "warning"),
    ]

    path.write_bytes(original.replace(b'"actor": "alice"', b'"actor": "mallory"'))
    await run_archival_sweep_job(db_session_factory, tmp_path)
    await run_divergence_check_job(db_session_factory, tmp_path)
    assert await _open_alerts(db_session_factory) == [
        ("audit_archive:divergence:diverged", "audit_archive_diverged", "critical"),
    ]

    path.write_bytes(original)
    await run_divergence_check_job(db_session_factory, tmp_path)
    await wait_for_announcements()
    assert await _open_alerts(db_session_factory) == []
    assert sent == [
        "The audit log is not being archived",
        "The audit archive could not be checked",
        "Cleared: The audit log is not being archived",
        "The audit log and its archive disagree",  # announced, then the old one cleared
        "Cleared: The audit archive could not be checked",
        "Cleared: The audit log and its archive disagree",
    ]
