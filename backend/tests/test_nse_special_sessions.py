"""Settings > NSE holidays > special sessions: sessions NSE announces outside its regular hours
(Muhurat trading on Diwali, Saturday disaster-recovery sessions ...), entered from its circular.

A session added here is one both clocks see at once: the Screener's session clock and, since gap P5
(the operator's decision of 2026-12-12), the trading layer's market hours, which the paper and live
engines and the schedulers read. Pinned below: both open at the session's hours only, and every
safety check still applies in a special session. All dates here are test dates, not claims about
any NSE circular.
"""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core.roles import Role
from src.data import nse_special_session_store
from src.data.nse_calendar import (
    SpecialSession,
    is_nse_trading_day,
    set_special_sessions,
    special_sessions,
)
from src.data.session_clock import session_at, sessions_on
from src.engine.paper_trading.market_hours import (
    is_market_open_ist,
    next_market_event,
    session_is_complete,
)
from src.models.audit_log import AuditLog
from src.models.nse_special_session import NseSpecialSession

ADMIN = "sessions-admin@example.com"
PM = "sessions-pm@example.com"
PASSWORD = "supersecret1"
BASE = "/api/v1/settings/nse-special-sessions"
IST = ZoneInfo("Asia/Kolkata")
SATURDAY = date(2027, 3, 20)
REPUBLIC_DAY = date(2027, 1, 26)  # a Tuesday, and a fixed-date holiday
TUESDAY = date(2027, 3, 23)  # an ordinary trading day


def _ist(day: date, hh: int, mm: int) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=IST)


async def _token(client: AsyncClient, email: str) -> dict[str, str]:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def admin(client: AsyncClient, make_user) -> dict[str, str]:
    await make_user(ADMIN, PASSWORD, Role.SYSTEM_ADMINISTRATOR)
    return await _token(client, ADMIN)


@pytest.fixture
async def pm(client: AsyncClient, make_user) -> dict[str, str]:
    await make_user(PM, PASSWORD, Role.PORTFOLIO_MANAGER)
    return await _token(client, PM)


# ---- the clock, without the API ----


def test_a_trading_day_has_the_regular_session_only_and_a_weekend_none():
    [regular] = sessions_on(TUESDAY)
    assert (regular.kind, regular.opens, regular.closes) == ("regular", time(9, 15), time(15, 30))
    assert sessions_on(SATURDAY) == []
    assert session_at(_ist(TUESDAY, 9, 15)) == regular
    assert session_at(_ist(TUESDAY, 15, 30)) == regular
    assert session_at(_ist(TUESDAY, 9, 14)) is None
    assert session_at(_ist(TUESDAY, 15, 31)) is None


def test_a_special_session_opens_the_screener_clock_at_its_hours_only():
    set_special_sessions([SpecialSession(SATURDAY, time(9, 15), time(10, 0), "DR session")])

    window = session_at(_ist(SATURDAY, 9, 30))
    assert window is not None and window.kind == "special" and window.name == "DR session"
    assert session_at(_ist(SATURDAY, 9, 14)) is None
    assert session_at(_ist(SATURDAY, 10, 1)) is None
    # naive means UTC: 04:00 UTC is 09:30 IST
    assert session_at(datetime(2027, 3, 20, 4, 0)) == window


def test_a_special_session_opens_the_trading_layer_clock_at_its_hours_only():
    # Gap P5: the paper and live engines trade in a special session. Both clocks agree, the day
    # stays a holiday (only the session's own hours open), and outside them the market is shut.
    set_special_sessions(
        [
            SpecialSession(SATURDAY, time(9, 15), time(10, 0), "DR session"),
            SpecialSession(REPUBLIC_DAY, time(18, 15), time(19, 15), "Muhurat trading"),
        ]
    )
    for day, hh, mm in ((SATURDAY, 9, 30), (REPUBLIC_DAY, 18, 30)):
        moment = _ist(day, hh, mm)
        assert session_at(moment) is not None
        assert is_market_open_ist(moment) is True
        assert is_nse_trading_day(day) is False
        assert session_is_complete(moment) is False  # the day's bar is still forming
    for day, hh, mm in (
        (SATURDAY, 10, 1),
        (SATURDAY, 9, 14),
        (REPUBLIC_DAY, 11, 0),
        (REPUBLIC_DAY, 19, 16),
    ):
        assert is_market_open_ist(_ist(day, hh, mm)) is False
        assert session_at(_ist(day, hh, mm)) is None
    assert session_is_complete(_ist(SATURDAY, 10, 0)) is True
    assert session_is_complete(_ist(date(2027, 3, 21), 12, 0)) is False  # a Sunday with no session
    # the next boundary counts the special sessions: the open, then the close, then Monday's open
    assert next_market_event(_ist(SATURDAY, 9, 0)) == _ist(SATURDAY, 9, 15)
    assert next_market_event(_ist(SATURDAY, 9, 30)) == _ist(SATURDAY, 10, 0)
    assert next_market_event(_ist(SATURDAY, 10, 30)) == _ist(date(2027, 3, 22), 9, 15)
    assert next_market_event(_ist(date(2027, 1, 25), 16, 0)) == _ist(REPUBLIC_DAY, 18, 15)


def test_a_special_session_after_the_close_of_a_trading_day_follows_the_regular_one():
    set_special_sessions([SpecialSession(TUESDAY, time(18, 0), time(19, 0), "Muhurat trading")])
    assert [w.kind for w in sessions_on(TUESDAY)] == ["regular", "special"]
    assert session_at(_ist(TUESDAY, 16, 0)) is None
    assert is_market_open_ist(_ist(TUESDAY, 16, 0)) is False
    assert is_market_open_ist(_ist(TUESDAY, 18, 30)) is True
    # the day's bar is complete only after the evening session, not at the regular close
    assert session_is_complete(_ist(TUESDAY, 16, 0)) is False
    assert session_is_complete(_ist(TUESDAY, 19, 0)) is True
    assert next_market_event(_ist(TUESDAY, 16, 0)) == _ist(TUESDAY, 18, 0)


def test_without_special_sessions_the_trading_clock_is_the_regular_one():
    set_special_sessions([])
    assert is_market_open_ist(_ist(TUESDAY, 9, 15)) is True
    assert is_market_open_ist(_ist(TUESDAY, 15, 30)) is True
    assert is_market_open_ist(_ist(TUESDAY, 15, 31)) is False
    assert is_market_open_ist(_ist(SATURDAY, 10, 0)) is False
    assert session_is_complete(_ist(TUESDAY, 15, 30)) is True
    assert next_market_event(_ist(TUESDAY, 15, 31)) == _ist(date(2027, 3, 24), 9, 15)


def test_no_safety_check_consults_the_clock():
    """A special session widens when the engines run, never what stops an order: the kill switch,
    the risk gate, the compliance checker, the correlation constraint, the naked-options scanner
    and the live caps decide without reading the market clock."""
    import inspect

    from src.engine import options_grounding
    from src.engine.risk import compliance, correlation_constraint, kill_switch
    from src.orchestration import kill_switch as kill_switch_orch
    from src.orchestration import live_subscription_limits, risk_gate

    for module in (
        kill_switch,
        kill_switch_orch,
        compliance,
        correlation_constraint,
        risk_gate,
        live_subscription_limits,
        options_grounding,
    ):
        source = inspect.getsource(module)
        assert "market_hours" not in source and "is_market_open" not in source, module.__name__


# ---- through the API ----


async def test_an_added_session_is_listed_audited_and_seen_by_the_clock_at_once(
    client, admin, db_session_factory
):
    resp = await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "  DR  session "},
        headers=admin,
    )

    assert resp.status_code == 201, resp.text
    assert resp.json() == {
        "date": "2027-03-20",
        "opens": "09:15",
        "closes": "10:00",
        "name": "DR session",
    }
    assert session_at(_ist(SATURDAY, 9, 30)) is not None
    assert is_market_open_ist(_ist(SATURDAY, 9, 30)) is True  # both clocks, at once (gap P5)

    listed = (await client.get("/api/v1/market-data/holidays?year=2027", headers=admin)).json()
    assert listed["special_sessions"] == [
        {
            "date": "2027-03-20",
            "weekday": "Saturday",
            "opens": "09:15",
            "closes": "10:00",
            "name": "DR session",
            "on_closed_day": True,
        }
    ]

    async with db_session_factory() as db:
        row = await db.get(NseSpecialSession, (SATURDAY, time(9, 15)))
        assert row is not None and row.added_by == ADMIN
        [audit] = (
            (
                await db.execute(
                    select(AuditLog).where(AuditLog.action == "nse_special_session.added")
                )
            )
            .scalars()
            .all()
        )
        assert audit.entity_id == "2027-03-20T09:15"
        assert audit.details == {"name": "DR session", "opens": "09:15", "closes": "10:00"}


async def test_two_sessions_on_one_day_may_not_overlap(client, admin):
    first = await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "DR 1"},
        headers=admin,
    )
    second = await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "11:30", "closes": "12:30", "name": "DR 2"},
        headers=admin,
    )
    clash = await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:45", "closes": "11:45", "name": "DR 3"},
        headers=admin,
    )

    assert first.status_code == 201 and second.status_code == 201
    assert clash.status_code == 409 and "overlaps" in clash.json()["detail"]
    assert [s.name for s in special_sessions(day=SATURDAY)] == ["DR 1", "DR 2"]


@pytest.mark.parametrize(
    ("payload", "status_code", "words"),
    [
        (
            {"date": "2027-03-23", "opens": "15:00", "closes": "16:00", "name": "X"},
            409,
            "open from 09:15",
        ),
        (
            {"date": "2027-03-20", "opens": "10:00", "closes": "10:00", "name": "X"},
            422,
            "end after it starts",
        ),
        (
            {"date": "2027-03-20", "opens": "11:00", "closes": "10:00", "name": "X"},
            422,
            "end after it starts",
        ),
        (
            {"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "   "},
            422,
            "its name",
        ),
        (
            {"date": "2041-03-16", "opens": "09:15", "closes": "10:00", "name": "X"},
            422,
            "2020 to 2040",
        ),
    ],
)
async def test_an_unusable_session_is_refused_in_words(client, admin, payload, status_code, words):
    resp = await client.post(BASE, json=payload, headers=admin)
    assert resp.status_code == status_code, resp.text
    assert words in resp.json()["detail"]
    assert special_sessions() == []


async def test_a_session_after_the_close_of_a_trading_day_is_taken(client, admin):
    resp = await client.post(
        BASE,
        json={"date": "2027-03-23", "opens": "18:00", "closes": "19:00", "name": "Muhurat"},
        headers=admin,
    )
    assert resp.status_code == 201, resp.text
    listed = (await client.get("/api/v1/market-data/holidays?year=2027", headers=admin)).json()
    assert listed["special_sessions"][0]["on_closed_day"] is False


async def test_removing_a_session_takes_it_off_the_clock_and_a_repeat_is_a_404(
    client, admin, db_session_factory
):
    await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "DR"},
        headers=admin,
    )

    removed = await client.delete(f"{BASE}/2027-03-20/09:15", headers=admin)
    again = await client.delete(f"{BASE}/2027-03-20/09:15", headers=admin)

    assert removed.status_code == 200, removed.text
    assert removed.json()["name"] == "DR"
    assert session_at(_ist(SATURDAY, 9, 30)) is None
    assert again.status_code == 404
    async with db_session_factory() as db:
        [audit] = (
            (
                await db.execute(
                    select(AuditLog).where(AuditLog.action == "nse_special_session.removed")
                )
            )
            .scalars()
            .all()
        )
        assert audit.entity_id == "2027-03-20T09:15"


async def test_only_a_system_administrator_changes_the_special_sessions(client, admin, pm):
    await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "DR"},
        headers=admin,
    )
    added = await client.post(
        BASE,
        json={"date": "2027-03-27", "opens": "09:15", "closes": "10:00", "name": "DR"},
        headers=pm,
    )
    removed = await client.delete(f"{BASE}/2027-03-20/09:15", headers=pm)

    assert added.status_code == 403 and removed.status_code == 403
    assert [s.day for s in special_sessions()] == [SATURDAY]
    # everyone reads them
    listed = await client.get("/api/v1/market-data/holidays?year=2027", headers=pm)
    assert len(listed.json()["special_sessions"]) == 1


async def test_sessions_entered_before_a_restart_are_loaded_at_startup(
    client, admin, db_session_factory
):
    await client.post(
        BASE,
        json={"date": "2027-03-20", "opens": "09:15", "closes": "10:00", "name": "DR"},
        headers=admin,
    )
    set_special_sessions([])  # a restart: the process starts with no overlay

    loaded = await nse_special_session_store.load_at_startup(db_session_factory)

    assert loaded == 1
    assert special_sessions() == [SpecialSession(SATURDAY, time(9, 15), time(10, 0), "DR")]
    assert session_at(datetime(2027, 3, 20, 4, 0, tzinfo=UTC)) is not None
