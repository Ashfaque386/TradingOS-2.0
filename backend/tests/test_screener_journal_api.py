"""Screener > Journal and the watchlist: trades the operator writes down, each linked to a copy of
where the stock stood on the Screener's board at the entry time, and the stocks whose order blocks
raise scanner alerts. Every role reads; only the writers change; every change is audited.

The stocks, prices and boards here are test data, not market data.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.models.audit_log import AuditLog
from src.models.fo_underlying import FoUnderlying
from src.models.screener_journal import JournalEntry
from src.orchestration.screener_journal import (
    NO_CASH_INDEX,
    NO_OVERNIGHT_CASH_SHORT,
    JournalRefused,
    board_context,
    gross_pnl,
    normalise_tags,
)
from src.orchestration.screener_minute import (
    MinuteScreener,
    ScreenerStore,
    reset_minute_screener,
)

IST = ZoneInfo("Asia/Kolkata")
PASSWORD = "supersecret1"
BASE = "/api/v1/screener/journal"
WATCH = "/api/v1/screener/watchlist"
DAY = date(2026, 12, 4)
USERS = {
    Role.SYSTEM_ADMINISTRATOR: "journal-admin@example.com",
    Role.PORTFOLIO_MANAGER: "journal-pm@example.com",
    Role.RISK_MANAGER: "journal-risk@example.com",
    Role.READ_ONLY_AUDITOR: "journal-auditor@example.com",
}


def _ist(day: date, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm, ss), tzinfo=IST)


def _board(as_of: datetime, *, final: bool = False, rank: int = 2) -> dict:
    snapshot = {
        "as_of": as_of.isoformat(),
        "day": DAY.isoformat(),
        "bullish": [
            {"rank": 1, "symbol": "TESTB", "score": 81.0},
            {"rank": rank, "symbol": "TESTA", "score": 64.5},
        ],
        "bearish": [],
        "off_board": {"TESTC": "no clear direction"},
    }
    if final:
        snapshot["final"] = True
    return snapshot


@pytest.fixture
def store(tmp_path):
    screener = MinuteScreener(ScreenerStore(tmp_path))
    reset_minute_screener(screener)
    yield screener.store
    reset_minute_screener(None)


@pytest.fixture
async def universe(db_session_factory):
    async with db_session_factory() as session:
        for symbol in ("TESTA", "TESTB", "TESTC"):
            session.add(
                FoUnderlying(
                    symbol=symbol,
                    kind="stock",
                    name=f"{symbol} test company",
                    listed=True,
                    list_source="test",
                    first_seen=DAY,
                    last_seen=DAY,
                )
            )
        await session.commit()


@pytest.fixture
async def headers(client: AsyncClient, make_user, universe) -> dict[Role, dict[str, str]]:
    out = {}
    for role, email in USERS.items():
        await make_user(email, PASSWORD, role)
        resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        out[role] = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    return out


def _entry(**overrides) -> dict:
    body = {
        "symbol": "testa",
        "side": "long",
        "quantity": 50,
        "entered_at": _ist(DAY, 10, 3, 20).isoformat(),
        "entry_price": 1200.5,
        "tags": ["Breakout", "  order block ", "breakout"],
        "notes": "Took the demand block retest.",
    }
    body.update(overrides)
    return body


async def _audit(db_session_factory, action: str) -> list[AuditLog]:
    async with db_session_factory() as session:
        return list(await session.scalars(select(AuditLog).where(AuditLog.action == action)))


# ---- pure ----


def test_gross_pnl_is_signed_for_the_side_and_none_while_open():
    assert gross_pnl("long", 50, 100.0, 104.25) == 212.5
    assert gross_pnl("short", 50, 100.0, 104.25) == -212.5
    assert gross_pnl("short", 10, 100.0, 95.0) == 50.0
    assert gross_pnl("long", 50, 100.0, None) is None


def test_tags_are_cleaned_and_bounded():
    assert normalise_tags(["Breakout", " order  block ", "breakout", ""]) == [
        "breakout",
        "order-block",
    ]
    with pytest.raises(JournalRefused, match="At most 10"):
        normalise_tags([f"t{i}" for i in range(11)])
    with pytest.raises(JournalRefused, match="at most 32"):
        normalise_tags(["x" * 33])


def test_the_board_context_names_side_rank_and_score_or_why_not():
    at = _ist(DAY, 10, 3)
    snapshot = _board(at)
    context, note = board_context(snapshot, "TESTA", at)
    assert note is None
    assert context is not None
    assert (context["where"], context["rank"], context["score"]) == ("bullish", 2, 64.5)
    assert context["final"] is False

    context, note = board_context(snapshot, "TESTC", at)
    assert context is not None
    assert (context["where"], context["reason"], note) == ("off", "no clear direction", None)

    context, note = board_context(snapshot, "ZZZ", at)
    assert context is not None and context["where"] == "absent"
    assert note == "ZZZ was not screened on that board."

    context, note = board_context(None, "TESTA", at)
    assert context is None
    assert note == "No Screener board was kept for 10:03 IST on 04 Dec 2026 or earlier that day."


def test_the_store_finds_the_board_as_it_stood_at_a_moment(tmp_path):
    store = ScreenerStore(tmp_path)
    assert store.snapshot_at(_ist(DAY, 10, 0)) is None  # no file
    for minute in (16, 17, 18):
        store.append_snapshot(DAY, _board(_ist(DAY, 9, minute), rank=minute - 14))
    assert store.snapshot_at(_ist(DAY, 9, 15, 59)) is None  # before the first board
    at = store.snapshot_at(_ist(DAY, 9, 17, 40))
    assert at is not None and at["as_of"] == _ist(DAY, 9, 17).isoformat()
    later = store.snapshot_at(_ist(DAY, 14, 0).astimezone(UTC))  # any offset, same moment
    assert later is not None and later["as_of"] == _ist(DAY, 9, 18).isoformat()
    assert store.snapshot_at(_ist(DAY + timedelta(days=1), 10, 0)) is None


# ---- the API ----


async def test_a_writer_adds_an_entry_linked_to_the_board_at_its_time(
    client, headers, store, db_session_factory
):
    store.append_snapshot(DAY, _board(_ist(DAY, 10, 2), rank=4))
    store.append_snapshot(DAY, _board(_ist(DAY, 10, 3), rank=2))
    store.append_snapshot(DAY, _board(_ist(DAY, 10, 4), rank=1))

    resp = await client.post(BASE, json=_entry(), headers=headers[Role.PORTFOLIO_MANAGER])
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["symbol"] == "TESTA"
    assert body["tags"] == ["breakout", "order-block"]
    assert body["gross_pnl"] is None  # still open
    assert body["screener_context"] == {
        "as_of": _ist(DAY, 10, 3).isoformat(),
        "day": DAY.isoformat(),
        "final": False,
        "where": "bullish",
        "rank": 2,
        "score": 64.5,
        "reason": None,
    }
    assert body["screener_context_note"] is None
    assert body["created_by"] == USERS[Role.PORTFOLIO_MANAGER]

    [row] = await _audit(db_session_factory, "journal_entry.created")
    assert row.actor == USERS[Role.PORTFOLIO_MANAGER]
    assert row.entity_id == body["id"]
    assert row.details["after"]["symbol"] == "TESTA"


async def test_with_no_board_kept_the_link_is_empty_and_says_why(client, headers, store):
    resp = await client.post(BASE, json=_entry(), headers=headers[Role.SYSTEM_ADMINISTRATOR])
    assert resp.status_code == 201
    assert resp.json()["screener_context"] is None
    assert "No Screener board was kept for 10:03 IST" in resp.json()["screener_context_note"]


async def test_every_writer_role_adds_and_the_auditor_only_reads(client, headers, store):
    for role in (Role.SYSTEM_ADMINISTRATOR, Role.PORTFOLIO_MANAGER, Role.RISK_MANAGER):
        assert (await client.post(BASE, json=_entry(), headers=headers[role])).status_code == 201
    auditor = headers[Role.READ_ONLY_AUDITOR]
    listed = await client.get(BASE, headers=auditor)
    assert listed.status_code == 200 and len(listed.json()) == 3
    entry_id = listed.json()[0]["id"]
    assert (await client.get(f"{BASE}/{entry_id}", headers=auditor)).status_code == 200
    assert (await client.post(BASE, json=_entry(), headers=auditor)).status_code == 403
    assert (
        await client.put(f"{BASE}/{entry_id}", json=_entry(), headers=auditor)
    ).status_code == 403
    assert (await client.delete(f"{BASE}/{entry_id}", headers=auditor)).status_code == 403
    assert (await client.post(WATCH, json={"symbol": "TESTA"}, headers=auditor)).status_code == 403
    assert (await client.get(WATCH, headers=auditor)).status_code == 200


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"symbol": "NOTASTOCK"}, "NOTASTOCK is not a stock or index in the F&O universe."),
        (
            {"entered_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()},
            "The entry time is in the future.",
        ),
        ({"exit_price": 1210.0}, "An exit needs both its time and its price."),
        (
            {"exited_at": _ist(DAY, 9, 50).isoformat(), "exit_price": 1210.0},
            "The exit is before the entry.",
        ),
    ],
)
async def test_an_entry_the_journal_cannot_take_is_refused_in_words(
    client, headers, store, db_session_factory, overrides, message
):
    resp = await client.post(BASE, json=_entry(**overrides), headers=headers[Role.RISK_MANAGER])
    assert resp.status_code == 422
    assert resp.json()["detail"] == message
    async with db_session_factory() as session:
        assert (await session.scalars(select(JournalEntry))).first() is None


async def test_a_time_without_its_offset_is_refused(client, headers, store):
    resp = await client.post(
        BASE, json=_entry(entered_at="2026-12-04T10:03:20"), headers=headers[Role.RISK_MANAGER]
    )
    assert resp.status_code == 422


async def test_replacing_an_entry_closes_it_relinks_on_a_new_time_and_audits_before_and_after(
    client, headers, store, db_session_factory
):
    store.append_snapshot(DAY, _board(_ist(DAY, 10, 3), rank=2))
    store.append_snapshot(DAY, _board(_ist(DAY, 15, 30), rank=5, final=True))
    pm = headers[Role.PORTFOLIO_MANAGER]
    created = (await client.post(BASE, json=_entry(), headers=pm)).json()

    # A note and an exit: the board link stays as it was.
    closed = _entry(exited_at=_ist(DAY, 14, 10).isoformat(), exit_price=1212.0, notes="Out.")
    resp = await client.put(
        f"{BASE}/{created['id']}", json=closed, headers=headers[Role.RISK_MANAGER]
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["gross_pnl"] == 575.0  # (1212 - 1200.5) x 50
    assert body["screener_context"]["rank"] == 2
    assert body["updated_by"] == USERS[Role.RISK_MANAGER]

    [row] = await _audit(db_session_factory, "journal_entry.updated")
    assert row.details["before"]["exit_price"] is None
    assert row.details["after"]["exit_price"] == 1212.0

    # A new entry time after the close: linked to the session's final board.
    moved = {**closed, "entered_at": _ist(DAY, 15, 45).isoformat(), "exited_at": None}
    moved["exit_price"] = None
    resp = await client.put(f"{BASE}/{created['id']}", json=moved, headers=pm)
    assert resp.status_code == 200
    context = resp.json()["screener_context"]
    assert (context["final"], context["rank"]) == (True, 5)


async def test_replacing_an_entry_that_does_not_exist_is_a_404(client, headers, store):
    resp = await client.put(
        f"{BASE}/{uuid.uuid4()}", json=_entry(), headers=headers[Role.PORTFOLIO_MANAGER]
    )
    assert resp.status_code == 404


async def test_a_writer_removes_an_entry_and_a_repeat_is_a_404(
    client, headers, store, db_session_factory
):
    pm = headers[Role.PORTFOLIO_MANAGER]
    created = (await client.post(BASE, json=_entry(), headers=pm)).json()
    assert (await client.delete(f"{BASE}/{created['id']}", headers=pm)).status_code == 204
    assert (await client.delete(f"{BASE}/{created['id']}", headers=pm)).status_code == 404
    assert (await client.get(f"{BASE}/{created['id']}", headers=pm)).status_code == 404
    [row] = await _audit(db_session_factory, "journal_entry.removed")
    assert row.details["before"]["symbol"] == "TESTA"


async def test_the_list_filters_by_exit_period_symbol_and_tag(client, headers, store):
    pm = headers[Role.PORTFOLIO_MANAGER]
    entries = [
        _entry(exited_at=_ist(DAY, 14, 0).isoformat(), exit_price=1190.0, tags=["fade"]),
        _entry(
            symbol="TESTB",
            side="short",
            entered_at=_ist(DAY - timedelta(days=30), 10, 0).isoformat(),
            exited_at=_ist(DAY - timedelta(days=30), 11, 0).isoformat(),
            exit_price=1100.0,
        ),
        _entry(symbol="TESTC"),  # open
    ]
    for body in entries:
        assert (await client.post(BASE, json=body, headers=pm)).status_code == 201

    month = {"exited_from": _ist(date(2026, 12, 1), 0, 0).isoformat()}
    month["exited_to"] = _ist(date(2027, 1, 1), 0, 0).isoformat()
    resp = await client.get(BASE, params=month, headers=pm)
    assert [e["symbol"] for e in resp.json()] == ["TESTA"]
    assert resp.json()[0]["gross_pnl"] == -525.0
    assert resp.headers["X-Total-Count"] == "1"

    assert len((await client.get(BASE, params={"symbol": "testb"}, headers=pm)).json()) == 1
    assert len((await client.get(BASE, params={"tag": "Fade"}, headers=pm)).json()) == 1
    everything = await client.get(BASE, params={"limit": 2}, headers=pm)
    assert len(everything.json()) == 2 and everything.headers["X-Total-Count"] == "3"


async def test_watching_a_stock_twice_is_a_409_and_unwatching_twice_a_404(
    client, headers, db_session_factory
):
    pm = headers[Role.PORTFOLIO_MANAGER]
    resp = await client.post(WATCH, json={"symbol": " testa "}, headers=pm)
    assert resp.status_code == 201 and resp.json()["symbol"] == "TESTA"
    assert (await client.post(WATCH, json={"symbol": "TESTA"}, headers=pm)).status_code == 409
    assert [w["symbol"] for w in (await client.get(WATCH, headers=pm)).json()] == ["TESTA"]
    assert (await client.delete(f"{WATCH}/testa", headers=pm)).status_code == 204
    assert (await client.delete(f"{WATCH}/TESTA", headers=pm)).status_code == 404
    assert len(await _audit(db_session_factory, "screener_watch.added")) == 1
    assert len(await _audit(db_session_factory, "screener_watch.removed")) == 1


async def test_watching_a_stock_outside_the_universe_is_refused(client, headers):
    resp = await client.post(
        WATCH, json={"symbol": "NOTASTOCK"}, headers=headers[Role.SYSTEM_ADMINISTRATOR]
    )
    assert resp.status_code == 422
    assert resp.json()["detail"] == "NOTASTOCK is not a stock or index in the F&O universe."


# ---- charges (gap P1; the estimate itself is checked in test_screener_journal_charges.py) ----

MONDAY = date(2026, 12, 7)


async def test_an_entry_says_what_was_traded_and_shows_gross_charges_and_net(
    client, headers, store
):
    closed = _entry(exited_at=_ist(DAY, 14, 10).isoformat(), exit_price=1212.0)
    resp = await client.post(BASE, json=closed, headers=headers[Role.PORTFOLIO_MANAGER])
    assert resp.status_code == 201
    body = resp.json()
    assert body["instrument"] == "equity"  # the default, as every entry before P1 was
    assert body["gross_pnl"] == 575.0
    assert body["charges_estimate"]["basis"] == "intraday"
    assert body["charges_estimate"]["total"] == 64.16
    assert body["charges_estimate"]["stt"] == 15.15
    assert (body["charges"], body["charges_source"], body["net_pnl"]) == (
        64.16,
        "estimated",
        510.84,
    )
    assert body["actual_charges"] is None and body["charges_estimate_note"] is None


async def test_charges_from_the_contract_note_replace_the_estimate_and_are_audited(
    client, headers, store, db_session_factory
):
    pm = headers[Role.PORTFOLIO_MANAGER]
    closed = _entry(exited_at=_ist(DAY, 14, 10).isoformat(), exit_price=1212.0)
    created = (await client.post(BASE, json=closed, headers=pm)).json()

    resp = await client.put(
        f"{BASE}/{created['id']}",
        json={**closed, "instrument": "futures", "actual_charges": 81.4},
        headers=pm,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["charges_estimate"]["basis"] == "futures"  # still shown beside the actual
    assert (body["charges"], body["charges_source"], body["net_pnl"]) == (81.4, "actual", 493.6)

    async with db_session_factory() as session:
        [row] = await session.scalars(
            select(AuditLog).where(AuditLog.action == "journal_entry.updated")
        )
    assert row.details["before"]["instrument"] == "equity"
    assert row.details["before"]["actual_charges"] is None
    assert row.details["after"]["instrument"] == "futures"
    assert row.details["after"]["actual_charges"] == 81.4


async def test_an_overnight_cash_short_has_no_net_until_actual_charges_are_entered(
    client, headers, store
):
    pm = headers[Role.PORTFOLIO_MANAGER]
    body = (
        await client.post(
            BASE,
            json=_entry(side="short", exited_at=_ist(MONDAY, 9, 40).isoformat(), exit_price=1190.0),
            headers=pm,
        )
    ).json()
    assert body["gross_pnl"] == 525.0
    assert body["charges_estimate"] is None
    assert body["charges_estimate_note"] == NO_OVERNIGHT_CASH_SHORT
    assert (body["charges"], body["net_pnl"]) == (None, None)


async def test_an_open_entry_has_no_charges_yet(client, headers, store):
    body = (await client.post(BASE, json=_entry(), headers=headers[Role.RISK_MANAGER])).json()
    assert body["charges_estimate"] is None and body["charges_estimate_note"] is None
    assert body["net_pnl"] is None


async def test_an_index_cannot_be_a_cash_market_trade(client, headers, store, db_session_factory):
    async with db_session_factory() as session:
        session.add(
            FoUnderlying(
                symbol="TESTIDX",
                kind="index",
                name="test index",
                listed=True,
                list_source="test",
                first_seen=DAY,
                last_seen=DAY,
            )
        )
        await session.commit()
    pm = headers[Role.PORTFOLIO_MANAGER]
    resp = await client.post(BASE, json=_entry(symbol="TESTIDX"), headers=pm)
    assert resp.status_code == 422
    assert resp.json()["detail"] == f"TESTIDX is an index. {NO_CASH_INDEX}"
    resp = await client.post(BASE, json=_entry(symbol="TESTIDX", instrument="futures"), headers=pm)
    assert resp.status_code == 201


@pytest.mark.parametrize(
    "overrides", [{"instrument": "crypto"}, {"actual_charges": -1.0}], ids=["instrument", "charges"]
)
async def test_an_unknown_instrument_or_negative_charges_are_refused(
    client, headers, store, overrides
):
    resp = await client.post(
        BASE, json=_entry(**overrides), headers=headers[Role.PORTFOLIO_MANAGER]
    )
    assert resp.status_code == 422


async def test_the_list_estimates_with_the_paper_engine_s_configured_rates(
    client, headers, store, monkeypatch
):
    monkeypatch.setitem(get_settings().paper_friction_overrides, "stt_intraday_sell_pct", 0.0005)
    closed = _entry(exited_at=_ist(DAY, 14, 10).isoformat(), exit_price=1212.0)
    await client.post(BASE, json=closed, headers=headers[Role.PORTFOLIO_MANAGER])
    [body] = (await client.get(BASE, headers=headers[Role.READ_ONLY_AUDITOR])).json()
    assert body["charges_estimate"]["stt"] == 30.3
    assert body["created_by"] == USERS[Role.PORTFOLIO_MANAGER]
