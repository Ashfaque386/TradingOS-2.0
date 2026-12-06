"""WORM archive tests (Build Spec §19): appending, and the
chain-divergence check correctly flagging a deliberately tampered archive
copy -- this phase's explicit acceptance criterion.
"""

import json
import subprocess

import pytest

from src.audit.archive import (
    append_entries_to_archive,
    last_archived_sequence,
    read_all_archived_entries,
    repair_torn_tail,
    run_archival_sweep,
    verify_archive_chain_divergence,
)
from src.audit.service import write_audit_entry


async def test_run_archival_sweep_writes_new_rows_and_is_idempotent(db_session_factory, tmp_path):
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await write_audit_entry(db, actor="bob", action="b")
        await db.commit()

    async with db_session_factory() as db:
        first = await run_archival_sweep(db, tmp_path)
    assert first.entries_archived == 2
    assert last_archived_sequence(tmp_path) == 2

    # A second sweep with no new rows archives nothing more.
    async with db_session_factory() as db:
        second = await run_archival_sweep(db, tmp_path)
    assert second.entries_archived == 0

    entries = read_all_archived_entries(tmp_path)
    assert [e.sequence for e in entries] == [1, 2]
    assert [e.actor for e in entries] == ["alice", "bob"]


async def test_run_archival_sweep_only_archives_new_rows_since_last_run(
    db_session_factory, tmp_path
):
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)

    async with db_session_factory() as db:
        await write_audit_entry(db, actor="bob", action="b")
        await db.commit()
    async with db_session_factory() as db:
        result = await run_archival_sweep(db, tmp_path)

    assert result.entries_archived == 1
    assert last_archived_sequence(tmp_path) == 2


async def test_verify_archive_chain_divergence_empty_archive_is_not_diverged(tmp_path):
    # No DB session needed at all -- an empty archive short-circuits before
    # ever touching the DB (see src/audit/archive.py's early return).
    class _NeverCalledSession:
        async def execute(self, *args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("should not query the DB for an empty archive")

    result = await verify_archive_chain_divergence(_NeverCalledSession(), tmp_path)
    assert result.diverged is False
    assert result.reason is not None


async def test_verify_archive_chain_divergence_valid_archive_matches_live_db(
    db_session_factory, tmp_path
):
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await write_audit_entry(db, actor="bob", action="b")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)

    async with db_session_factory() as db:
        result = await verify_archive_chain_divergence(db, tmp_path)

    assert result.diverged is False
    assert result.archive_internally_valid is True
    assert result.live_db_matches_archive is True


def _clear_append_only(path) -> None:
    """`append_entries_to_archive` attempts `chattr +a` on first creation
    (src/audit/archive.py) -- and it genuinely succeeds in this sandbox,
    so a tamper test must first clear that OS-level attribute before it
    can rewrite the file at all, exactly like a real attacker would need
    root plus CAP_LINUX_IMMUTABLE to bypass it. This is simulating that
    bypass to prove the *detection* logic, not defeating the protection
    itself -- the module's own docstring is explicit that the OS attribute
    is defense in depth, not the sole guarantee.
    """
    try:
        subprocess.run(["chattr", "-a", str(path)], capture_output=True, check=False)
    except FileNotFoundError:
        # No chattr binary (e.g. the slim backend image): nothing could
        # have set the attribute in the first place, so there is nothing
        # to clear.
        pass


async def test_verify_archive_chain_divergence_flags_a_tampered_archive_copy(
    db_session_factory, tmp_path
):
    """The explicit acceptance criterion: tamper with the archive's own
    on-disk NDJSON file (not the live DB) and confirm the divergence check
    catches it and reports the exact sequence where it starts.
    """
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await write_audit_entry(db, actor="bob", action="b")
        await write_audit_entry(db, actor="carol", action="c")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)

    archive_path = tmp_path / "audit_log.ndjson"
    _clear_append_only(archive_path)
    lines = archive_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3

    # Tamper with sequence 2's archived actor, leaving its stored hash
    # untouched -- exactly what an attacker editing a file in place would
    # produce (unless they also recompute a fresh hash chain from that
    # point forward, which is a separate, still-detected failure mode
    # covered by the "archive internally invalid" branch below).
    tampered = json.loads(lines[1])
    assert tampered["sequence"] == 2
    tampered["actor"] = "mallory"
    lines[1] = json.dumps(tampered, sort_keys=True)
    archive_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async with db_session_factory() as db:
        result = await verify_archive_chain_divergence(db, tmp_path)

    assert result.diverged is True
    assert result.first_diverged_sequence == 2


async def test_verify_archive_chain_divergence_flags_a_broken_internal_archive_chain(
    db_session_factory, tmp_path
):
    """A different tamper shape: rewrite an archived row's `hash` field
    itself, breaking the archive's own internal chain (previous_hash of
    the next row no longer matches) before it's even compared to the live
    DB.
    """
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await write_audit_entry(db, actor="bob", action="b")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)

    archive_path = tmp_path / "audit_log.ndjson"
    _clear_append_only(archive_path)
    lines = archive_path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["hash"] = "f" * 64
    lines[0] = json.dumps(first, sort_keys=True)
    archive_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async with db_session_factory() as db:
        result = await verify_archive_chain_divergence(db, tmp_path)

    assert result.diverged is True
    assert result.archive_internally_valid is False


async def test_append_entries_to_archive_no_entries_is_a_no_op(tmp_path):
    result = append_entries_to_archive(tmp_path, [])
    assert result.entries_archived == 0
    assert not (tmp_path / "audit_log.ndjson").exists()


# --- A torn write (2026-12-03) -------------------------------------------------------------
# On 2026-11-20 the live archive was left with 784 NUL bytes after sequence 856: an append that
# extended the file but never got its data onto disk. Every sweep and divergence check then
# failed on them, for 13 days, with nothing but a log line to show it.


async def _archive_two_entries(db_session_factory, tmp_path):
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await write_audit_entry(db, actor="bob", action="b")
        await db.commit()
    async with db_session_factory() as db:
        await run_archival_sweep(db, tmp_path)
    path = tmp_path / "audit_log.ndjson"
    # A torn write happened on a host where `chattr +a` was not available (the live one, and most
    # containers), so the repair can truncate. Where the attribute is set, see the test below.
    _clear_append_only(path)
    return path


async def test_a_sweep_cuts_off_a_torn_tail_of_zeros_and_carries_on(db_session_factory, tmp_path):
    path = await _archive_two_entries(db_session_factory, tmp_path)
    intact = path.read_bytes()
    with path.open("ab") as f:
        f.write(b"\x00" * 784)
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="carol", action="c")
        await db.commit()

    async with db_session_factory() as db:
        result = await run_archival_sweep(db, tmp_path)

    assert result.torn_tail_bytes_removed == 784
    assert result.entries_archived == 1
    data = path.read_bytes()
    assert b"\x00" not in data
    assert data.startswith(intact)
    assert [e.sequence for e in read_all_archived_entries(tmp_path)] == [1, 2, 3]


async def test_where_the_archive_is_append_only_a_torn_tail_stops_the_sweep_and_nothing_is_added(
    db_session_factory, tmp_path
):
    # `chattr +a` forbids truncating, so the repair cannot cut the zeros. The sweep must then fail
    # (its gauge and alert say so) rather than append after them and spoil the next entry too.
    async with db_session_factory() as db:
        await write_audit_entry(db, actor="alice", action="a")
        await db.commit()
    async with db_session_factory() as db:
        first = await run_archival_sweep(db, tmp_path)
    path = tmp_path / "audit_log.ndjson"
    if not first.made_append_only:
        pytest.skip("chattr +a is not available here (no binary or no CAP_LINUX_IMMUTABLE)")
    try:
        with path.open("ab") as f:  # append mode is what +a still allows
            f.write(b"\x00" * 64)
        torn = path.read_bytes()
        async with db_session_factory() as db:
            await write_audit_entry(db, actor="bob", action="b")
            await db.commit()

        async with db_session_factory() as db:
            with pytest.raises(OSError):
                await run_archival_sweep(db, tmp_path)

        assert path.read_bytes() == torn
    finally:
        _clear_append_only(path)


async def test_the_divergence_check_reads_past_a_torn_tail_before_any_repair(
    db_session_factory, tmp_path
):
    path = await _archive_two_entries(db_session_factory, tmp_path)
    with path.open("ab") as f:
        f.write(b"\x00" * 16)

    assert last_archived_sequence(tmp_path) == 2
    async with db_session_factory() as db:
        result = await verify_archive_chain_divergence(db, tmp_path)
    assert result.diverged is False
    assert path.read_bytes().endswith(b"\x00" * 16)  # reading never changes the file


async def test_a_tail_that_is_not_all_zeros_is_left_alone_and_still_fails(
    db_session_factory, tmp_path
):
    # Half an entry, or anything else, is not a recognised torn write: it might be tampering,
    # so it is neither cut off nor skipped.
    path = await _archive_two_entries(db_session_factory, tmp_path)
    with path.open("ab") as f:
        f.write(b'{"sequence": 3, "act\x00\x00')
    before = path.read_bytes()

    assert repair_torn_tail(tmp_path) == 0
    assert path.read_bytes() == before
    with pytest.raises(json.JSONDecodeError):
        read_all_archived_entries(tmp_path)


def test_repairing_an_archive_that_does_not_exist_or_is_whole_changes_nothing(tmp_path):
    assert repair_torn_tail(tmp_path) == 0
    path = tmp_path / "audit_log.ndjson"
    path.write_bytes(b'{"a": 1}\n')
    assert repair_torn_tail(tmp_path) == 0
    assert path.read_bytes() == b'{"a": 1}\n'
