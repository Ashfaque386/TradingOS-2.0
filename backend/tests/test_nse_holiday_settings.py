"""Settings > NSE calendar: a holiday a person adds.

A date added here is a holiday to every reader of the calendar at once, is listed as "added in
Settings", and survives a restart. Dates the calendar already has cannot be added again, and the
fixed-date ones cannot be removed. (What the daily check of NSE's list does, and changing or
removing its dates, is in test_nse_holiday_fetch.py.)
"""

from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.core.roles import Role
from src.data import nse_holiday_store
from src.data.nse_calendar import (
    SOURCE_SETTINGS,
    calendar_file_covers_year,
    is_nse_trading_day,
    set_settings_holidays,
    settings_holidays,
)
from src.models.audit_log import AuditLog
from src.models.nse_holiday import NseHoliday

ADMIN = "holidays-admin@example.com"
PM = "holidays-pm@example.com"
PASSWORD = "supersecret1"
BASE = "/api/v1/settings/nse-holidays"
HOLI_2027 = date(2027, 3, 22)  # a Monday; a test date, not a claim about NSE's 2027 circular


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


async def test_an_added_holiday_closes_the_market_that_day_at_once_and_is_listed(
    client, admin, db_session_factory
):
    assert is_nse_trading_day(HOLI_2027) is True

    resp = await client.post(BASE, json={"date": "2027-03-22", "name": "  Holi  "}, headers=admin)

    assert resp.status_code == 201, resp.text
    assert resp.json() == {"date": "2027-03-22", "name": "Holi"}
    assert is_nse_trading_day(HOLI_2027) is False
    assert calendar_file_covers_year(2027) is True

    listed = await client.get("/api/v1/market-data/holidays?year=2027", headers=admin)
    body = listed.json()
    assert body["calendar_file_covers_year"] is True and body["warning"] is None
    [holi] = [h for h in body["holidays"] if h["date"] == "2027-03-22"]
    assert holi["name"] == "Holi" and holi["source"] == SOURCE_SETTINGS

    async with db_session_factory() as db:
        row = await db.get(NseHoliday, HOLI_2027)
        assert row is not None and row.added_by == ADMIN
        [audit] = (
            (await db.execute(select(AuditLog).where(AuditLog.action == "nse_holiday.added")))
            .scalars()
            .all()
        )
        assert audit.entity_id == "2027-03-22" and audit.details == {"name": "Holi"}


async def test_a_year_with_nothing_entered_still_warns_and_points_to_settings(client, admin):
    resp = await client.get("/api/v1/market-data/holidays?year=2027", headers=admin)

    assert resp.json()["calendar_file_covers_year"] is False
    assert "Settings > NSE calendar" in resp.json()["warning"]
    # Never read here: the page says so, and claims nothing about what NSE lists.
    assert resp.json()["nse"]["read_at"] is None
    assert {h["on_nse_list"] for h in resp.json()["holidays"]} == {None}


async def _audit_count(db_session_factory) -> int:
    async with db_session_factory() as db:
        return len((await db.execute(select(AuditLog.sequence))).all())


async def test_removing_a_holiday_makes_the_day_a_trading_day_again_and_a_repeat_is_a_404(
    client, admin, db_session_factory
):
    await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)

    resp = await client.delete(f"{BASE}/2027-03-22", headers=admin)

    assert resp.status_code == 200 and resp.json()["name"] == "Holi"
    assert is_nse_trading_day(HOLI_2027) is True
    before = await _audit_count(db_session_factory)
    again = await client.delete(f"{BASE}/2027-03-22", headers=admin)
    assert again.status_code == 404
    assert await _audit_count(db_session_factory) == before
    async with db_session_factory() as db:
        assert await db.get(NseHoliday, HOLI_2027) is None
        removed = (
            (await db.execute(select(AuditLog).where(AuditLog.action == "nse_holiday.removed")))
            .scalars()
            .all()
        )
        assert len(removed) == 1


@pytest.mark.parametrize(
    ("day", "words"),
    [
        ("2027-01-26", "Republic Day, which the calendar always has"),
        ("2026-03-03", "in the calendar file"),
    ],
)
async def test_a_date_the_calendar_already_has_cannot_be_added_again(client, admin, day, words):
    resp = await client.post(BASE, json={"date": day, "name": "Again"}, headers=admin)

    assert resp.status_code == 409
    assert words in resp.json()["detail"]


async def test_the_same_date_cannot_be_added_twice(client, admin):
    await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)

    resp = await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)

    assert resp.status_code == 409 and "already been added" in resp.json()["detail"]


@pytest.mark.parametrize(
    ("payload", "words"),
    [
        ({"date": "2027-03-22", "name": "   "}, "Give the holiday its name"),
        ({"date": "2027-03-22", "name": "x" * 81}, "at most 80 characters"),
        ({"date": "2041-03-22", "name": "Holi"}, "covers 2020 to 2040"),
    ],
)
async def test_an_unusable_name_or_date_is_refused_in_words(client, admin, payload, words):
    resp = await client.post(BASE, json=payload, headers=admin)

    assert resp.status_code == 422
    assert words in resp.json()["detail"]
    assert settings_holidays() == {}


async def test_a_fixed_date_holiday_cannot_be_removed_and_a_day_that_is_none_is_a_404(
    client, admin
):
    fixed = await client.delete(f"{BASE}/2027-01-26", headers=admin)
    never = await client.delete(f"{BASE}/2027-06-15", headers=admin)

    assert fixed.status_code == 409 and "Republic Day" in fixed.json()["detail"]
    assert never.status_code == 404
    assert is_nse_trading_day(date(2027, 1, 26)) is False


async def test_only_a_system_administrator_changes_the_holidays(client, pm):
    added = await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=pm)
    removed = await client.delete(f"{BASE}/2027-03-22", headers=pm)

    assert added.status_code == 403 and removed.status_code == 403
    assert is_nse_trading_day(HOLI_2027) is True


async def test_holidays_entered_before_a_restart_are_loaded_at_startup(
    client, admin, db_session_factory
):
    await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)
    set_settings_holidays({})  # a restart: the process starts with no overlay

    loaded = await nse_holiday_store.load_at_startup(db_session_factory)

    assert loaded == 1
    assert settings_holidays() == {HOLI_2027: "Holi"}
    assert is_nse_trading_day(HOLI_2027) is False
