"""The daily check of NSE's holiday list (src/data/nse_holiday_fetch.py and calendar_jobs.py).

NSE's real answers of 25 December 2026 stand in for its site. What matters here is what a check may
change (only what an earlier check added, only from today on), what it must leave alone (anything a
person entered, changed or removed), and that a list which cannot be trusted changes nothing.
"""

import copy
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data import nse_holiday_fetch
from src.data.calendar_sources import CalendarSourceError
from src.data.nse_calendar import calendar_file_covers_year, is_nse_trading_day
from src.models.audit_log import AuditLog
from src.models.engine_alert_event import EngineAlertEvent
from src.models.market_data_provenance import MarketDataProvenance
from src.models.nse_holiday import NseHoliday
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestration import calendar_jobs

SAVED = Path(__file__).parent / "fixtures" / "calendars"
MASTER = json.loads((SAVED / "nse_holiday_master_2026.json").read_text(encoding="utf-8"))
CIRCULARS = json.loads((SAVED / "nse_circulars_december_2026.json").read_text(encoding="utf-8"))
CIRCULAR_PDF = (SAVED / "nse_holiday_circular_2027.pdf").read_bytes()
CHRISTMAS = datetime(2026, 12, 25, 2, 20, tzinfo=UTC)  # 07:50 IST
AUTUMN = datetime(2026, 9, 1, 2, 20, tzinfo=UTC)
HOLI_2027 = date(2027, 3, 22)
ADMIN = "calendar-admin@example.com"
PASSWORD = "supersecret1"


class Nse:
    """NSE's site, with what it says and whether it answers."""

    def __init__(self, master=MASTER, circulars=CIRCULARS, down: bool = False) -> None:
        self.master, self.circulars, self.down = copy.deepcopy(master), circulars, down
        self.fetched_files: list[str] = []

    def _answer(self, what):
        if self.down:
            raise CalendarSourceError("NSE answered 403")
        return what

    async def nse_holidays(self):
        return self._answer(self.master)

    async def nse_circulars(self, first, last):
        assert first == date(first.year, 12, 1) and first <= last
        return self._answer(self.circulars)

    async def nse_circular(self, name):
        self.fetched_files.append(name)
        return self._answer(CIRCULAR_PDF)

    def add(self, day: date, name: str) -> None:
        self.master["CM"].append(
            {
                "tradingDate": day.strftime("%d-%b-%Y"),
                "weekDay": day.strftime("%A"),
                "description": name,
            }
        )

    def drop(self, day: date) -> None:
        stamp = day.strftime("%d-%b-%Y")
        self.master["CM"] = [r for r in self.master["CM"] if r["tradingDate"] != stamp]


async def _check(db_session_factory, nse, now=CHRISTMAS):
    async with db_session_factory() as db:
        return await calendar_jobs.check_nse_calendar(
            db, nse, session_factory=db_session_factory, now=now
        )


async def _rows(db_session_factory) -> dict[date, NseHoliday]:
    async with db_session_factory() as db:
        return {r.day: r for r in (await db.execute(select(NseHoliday))).scalars()}


async def _open_alerts(db_session_factory) -> dict[str, EngineAlertEvent]:
    async with db_session_factory() as db:
        rows = await db.execute(
            select(EngineAlertEvent).where(
                EngineAlertEvent.resolved_at.is_(None), EngineAlertEvent.key.like("calendar:%")
            )
        )
        return {r.key: r for r in rows.scalars()}


# ---- a check that finds something ----


async def test_in_december_next_years_list_comes_in_and_every_reader_sees_it(db_session_factory):
    assert is_nse_trading_day(HOLI_2027) and not calendar_file_covers_year(2027)

    outcome = await _check(db_session_factory, Nse())

    assert outcome.problems == [] and outcome.years == [2026, 2027]
    rows = await _rows(db_session_factory)
    # The fixed dates (Republic Day ...) are in the calendar already; weekend ones are listed too.
    assert len(rows) == 13 and date(2027, 1, 26) not in rows
    holi = rows[HOLI_2027]
    assert (holi.name, holi.source, holi.added_by) == ("Holi", "nse", "NSE")
    assert holi.source_url.endswith("/content/circulars/CMTR78111.pdf")
    assert not is_nse_trading_day(HOLI_2027) and calendar_file_covers_year(2027)
    async with db_session_factory() as db:
        [entry] = (
            await db.execute(
                select(AuditLog).where(AuditLog.action == "nse_holiday.updated_from_nse")
            )
        ).scalars()
        assert entry.actor == "system" and len(entry.details["changes"]) == 13
        [line] = (await db.execute(select(OrchestratorDecision))).scalars()
        assert (line.agent, line.step, line.verdict) == ("macro-agent", "calendar", "changed")
        assert line.reason.startswith("Read NSE's holiday list for 2026 and 2027: added ")
        assert line.reason.endswith(", and 7 more.")


async def test_a_second_check_changes_nothing_and_does_not_fetch_the_same_circular_again(
    db_session_factory,
):
    await _check(db_session_factory, Nse())
    nse = Nse()

    outcome = await _check(db_session_factory, nse, CHRISTMAS + timedelta(days=1))

    assert outcome.changes == [] and nse.fetched_files == []
    assert len(await _rows(db_session_factory)) == 13
    async with db_session_factory() as db:
        run = await nse_holiday_fetch.last_run(db)
        # What NSE lists, and the last change, are carried over: the Settings page shows them.
        assert set(run.details["lists"]) == {"2026", "2027"}
        assert len(run.details["last_change"]["changes"]) == 13


async def test_outside_december_only_this_years_list_is_read(db_session_factory):
    nse = Nse(circulars={"unexpected": True})

    outcome = await _check(db_session_factory, nse, AUTUMN)

    assert outcome.years == [2026] and outcome.problems == []


async def test_a_holiday_nse_announces_at_short_notice_is_in_the_next_morning(db_session_factory):
    election = date(2026, 9, 23)
    nse = Nse()
    nse.add(election, "General Assembly Elections")

    outcome = await _check(db_session_factory, nse, AUTUMN)

    # NSE lists the coming Sunday it names a holiday too; it shuts nothing.
    sunday = date(2026, 11, 8)
    assert [(c.day, c.what) for c in outcome.changes] == [(election, "added"), (sunday, "added")]
    assert not is_nse_trading_day(election)


async def test_a_date_nse_moves_is_moved_and_a_renamed_one_renamed(db_session_factory):
    nse = Nse()
    nse.add(date(2026, 9, 23), "Id-E-Milad")
    nse.add(date(2026, 9, 25), "Special closure")
    await _check(db_session_factory, nse, AUTUMN)

    nse.drop(date(2026, 9, 23))
    nse.add(date(2026, 9, 24), "Id-E-Milad")
    nse.master["CM"] = [
        {**r, "description": "Election"} if r["description"] == "Special closure" else r
        for r in nse.master["CM"]
    ]
    outcome = await _check(db_session_factory, nse, AUTUMN + timedelta(days=1))

    assert sorted((c.day.day, c.name, c.what) for c in outcome.changes) == [
        (23, "Id-E-Milad", "dropped"),
        (24, "Id-E-Milad", "added"),
        (25, "Election", "renamed"),
    ]
    assert is_nse_trading_day(date(2026, 9, 23)) and not is_nse_trading_day(date(2026, 9, 24))


async def test_the_past_is_never_changed(db_session_factory):
    nse = Nse()
    nse.add(date(2026, 7, 15), "A day in July")  # announced and gone before the app looked

    outcome = await _check(db_session_factory, nse, AUTUMN)

    assert all(c.day > AUTUMN.date() for c in outcome.changes)
    assert is_nse_trading_day(date(2026, 7, 15))


# ---- what a person decided ----


async def test_a_persons_own_dates_are_never_touched(db_session_factory):
    async with db_session_factory() as db:
        db.add(NseHoliday(day=HOLI_2027, name="Holi (mine)", added_by=ADMIN))
        db.add(NseHoliday(day=date(2027, 2, 10), name="Not NSE's", added_by=ADMIN))
        await db.commit()

    await _check(db_session_factory, Nse())

    rows = await _rows(db_session_factory)
    assert (rows[HOLI_2027].name, rows[HOLI_2027].source) == ("Holi (mine)", "settings")
    assert rows[date(2027, 2, 10)].source == "settings"  # NSE does not list it: still there


@pytest.fixture
async def admin(client, make_user) -> dict[str, str]:
    await make_user(ADMIN, PASSWORD, Role.SYSTEM_ADMINISTRATOR)
    resp = await client.post("/api/v1/auth/login", json={"email": ADMIN, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


BASE = "/api/v1/settings/nse-holidays"


async def _calendar(client, admin, year=2027) -> dict:
    return (await client.get(f"/api/v1/market-data/holidays?year={year}", headers=admin)).json()


async def test_a_date_a_person_removes_stays_removed_until_they_put_it_back(
    client, admin, db_session_factory
):
    await _check(db_session_factory, Nse())

    removed = await client.delete(f"{BASE}/2027-03-22", headers=admin)
    await _check(db_session_factory, Nse(), CHRISTMAS + timedelta(days=1))

    assert removed.status_code == 200 and is_nse_trading_day(HOLI_2027)
    calendar = await _calendar(client, admin)
    left_out = calendar["left_out"]
    assert [(d["date"], d["name"], d["removed_by"], d["on_nse_list"]) for d in left_out] == [
        ("2027-03-22", "Holi", ADMIN, True)
    ]  # fmt: skip

    put_back = await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)

    assert put_back.status_code == 201 and not is_nse_trading_day(HOLI_2027)
    calendar = await _calendar(client, admin)
    assert calendar["left_out"] == []
    [holi] = [h for h in calendar["holidays"] if h["date"] == "2027-03-22"]
    assert (holi["origin"], holi["source"]) == ("nse", "from NSE")  # NSE's again, as before


async def test_a_persons_own_copy_of_a_listed_date_stays_removed_too(
    client, admin, db_session_factory
):
    """Entered by hand before NSE's list was read here: removing it must not last one night only."""
    await client.post(BASE, json={"date": "2027-03-22", "name": "Holi"}, headers=admin)
    await _check(db_session_factory, Nse())

    await client.delete(f"{BASE}/2027-03-22", headers=admin)
    await _check(db_session_factory, Nse(), CHRISTMAS + timedelta(days=1))

    assert is_nse_trading_day(HOLI_2027)


async def test_a_changed_date_is_the_persons_from_then_on(client, admin, db_session_factory):
    await _check(db_session_factory, Nse())

    renamed = await client.put(
        f"{BASE}/2027-03-22", json={"date": "2027-03-22", "name": "Holi, second day"}, headers=admin
    )
    moved = await client.put(
        f"{BASE}/2027-03-10", json={"date": "2027-03-11", "name": "Eid"}, headers=admin
    )
    await _check(db_session_factory, Nse(), CHRISTMAS + timedelta(days=1))

    assert renamed.status_code == 200 and moved.json() == {"date": "2027-03-11", "name": "Eid"}
    calendar = await _calendar(client, admin)
    by_day = {h["date"]: h for h in calendar["holidays"]}
    assert by_day["2027-03-22"]["name"] == "Holi, second day"
    assert by_day["2027-03-22"]["origin"] == "settings"
    assert "2027-03-10" not in by_day and is_nse_trading_day(date(2027, 3, 10))
    assert by_day["2027-03-11"]["on_nse_list"] is False  # the page can say NSE has it otherwise
    assert [d["date"] for d in calendar["left_out"]] == ["2027-03-10"]


async def test_a_date_from_the_calendar_file_can_be_changed_or_removed_as_well(client, admin):
    diwali = date(2026, 11, 10)
    assert not is_nse_trading_day(diwali)

    renamed = await client.put(
        f"{BASE}/2026-11-10", json={"date": "2026-11-10", "name": "Diwali"}, headers=admin
    )
    assert renamed.status_code == 200 and not is_nse_trading_day(diwali)
    removed = await client.delete(f"{BASE}/2026-11-10", headers=admin)
    assert removed.status_code == 200 and is_nse_trading_day(diwali)
    put_back = await client.post(BASE, json={"date": "2026-11-10", "name": "Diwali"}, headers=admin)
    assert put_back.status_code == 201 and not is_nse_trading_day(diwali)


async def test_a_change_that_makes_no_sense_is_refused(client, admin):
    fixed = await client.put(
        f"{BASE}/2027-01-26", json={"date": "2027-01-27", "name": "Moved"}, headers=admin
    )
    unknown = await client.put(
        f"{BASE}/2027-06-15", json={"date": "2027-06-15", "name": "Nothing"}, headers=admin
    )
    taken = await client.put(
        f"{BASE}/2026-11-10", json={"date": "2026-12-25", "name": "Diwali"}, headers=admin
    )

    assert (fixed.status_code, unknown.status_code, taken.status_code) == (409, 404, 409)
    assert "Republic Day, which the calendar always has" in fixed.json()["detail"]
    assert not is_nse_trading_day(date(2026, 11, 10))  # a refused move leaves the day as it was


# ---- a list that cannot be trusted, and a site that does not answer ----


async def test_a_list_that_does_not_hold_together_changes_nothing_and_is_an_alert(
    db_session_factory,
):
    nse = Nse()
    nse.add(date(2026, 9, 23), "A holiday")
    nse.master["CM"][-1]["weekDay"] = "Friday"  # it is a Wednesday

    outcome = await _check(db_session_factory, nse, AUTUMN)

    assert outcome.years == [] and "as a Friday; it is a Wednesday" in outcome.refused[0]
    assert await _rows(db_session_factory) == {}
    alert = (await _open_alerts(db_session_factory))["calendar:nse:refused"]
    assert alert.severity == "warning" and "Settings > NSE calendar" in alert.detail

    nse.master["CM"][-1]["weekDay"] = "Wednesday"
    await _check(db_session_factory, nse, AUTUMN + timedelta(days=1))
    assert "calendar:nse:refused" not in await _open_alerts(db_session_factory)


async def test_a_list_that_suddenly_loses_many_dates_is_not_believed(db_session_factory):
    await _check(db_session_factory, Nse())
    thinner = Nse()
    thinner.master["CM"] = [
        {"tradingDate": d.strftime("%d-%b-%Y"), "weekDay": d.strftime("%A"), "description": "X"}
        for d in (date(2027, m, 5) for m in range(1, 13))
    ]

    outcome = await _check(db_session_factory, thinner, datetime(2027, 1, 2, 3, tzinfo=UTC))

    assert "no longer has 13 dates it had before" in outcome.refused[0]
    assert len(await _rows(db_session_factory)) == 13 and not is_nse_trading_day(HOLI_2027)


async def test_a_site_that_does_not_answer_is_an_alert_only_once_it_goes_on(db_session_factory):
    await _check(db_session_factory, Nse(), datetime.now(UTC))
    down = Nse(down=True)

    first = await _check(db_session_factory, down, datetime.now(UTC) + timedelta(days=1))
    assert first.years == [] and first.unreachable[0] == "NSE answered 403"
    assert "calendar:nse:unreachable" not in await _open_alerts(db_session_factory)

    await _check(db_session_factory, down, datetime.now(UTC) + timedelta(days=4))
    assert "calendar:nse:unreachable" in await _open_alerts(db_session_factory)


async def test_around_new_year_last_years_page_is_not_a_problem(db_session_factory):
    await _check(db_session_factory, Nse())

    outcome = await _check(db_session_factory, Nse(), datetime(2027, 1, 1, 3, tzinfo=UTC))

    assert outcome.problems == [] and outcome.years == [] and outcome.changes == []
    assert not is_nse_trading_day(HOLI_2027)
    async with db_session_factory() as db:
        run = await nse_holiday_fetch.last_run(db)
        assert run.status == "success" and set(run.details["lists"]) == {"2027"}


async def test_a_holiday_of_the_calendar_file_that_nse_does_not_list_is_pointed_out(
    client, admin, db_session_factory
):
    nse = Nse()
    nse.drop(date(2026, 11, 24))

    await _check(db_session_factory, nse, AUTUMN)

    alert = (await _open_alerts(db_session_factory))["calendar:nse:difference"]
    assert "24 Nov 2026 (Prakash Gurpurb" in alert.detail
    assert not is_nse_trading_day(date(2026, 11, 24))  # said, not changed

    await client.delete(f"{BASE}/2026-11-24", headers=admin)
    await _check(db_session_factory, nse, AUTUMN + timedelta(days=1))
    assert "calendar:nse:difference" not in await _open_alerts(db_session_factory)


# ---- the job, and "Check now" ----


async def test_the_job_does_its_work_once_a_day_and_not_at_all_when_switched_off(
    db_session_factory, monkeypatch
):
    now = datetime.now(UTC)
    monkeypatch.setattr(get_settings(), "nse_calendar_fetch", "off")
    assert await calendar_jobs.run_nse_calendar_job(db_session_factory, source=Nse()) is None

    monkeypatch.setattr(get_settings(), "nse_calendar_fetch", "on")
    ran = [
        await calendar_jobs.run_nse_calendar_job(db_session_factory, source=Nse(), now=moment)
        for moment in (now, now + timedelta(hours=3), now + timedelta(days=1))
    ]

    assert [r is not None for r in ran] == [True, False, True]


async def test_a_failed_check_is_tried_again_the_next_time_the_app_starts(
    db_session_factory, monkeypatch
):
    monkeypatch.setattr(get_settings(), "nse_calendar_fetch", "on")
    await calendar_jobs.run_nse_calendar_job(db_session_factory, source=Nse(down=True))

    assert await calendar_jobs.run_nse_calendar_job(db_session_factory, source=Nse()) is not None


async def test_the_job_never_raises(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "nse_calendar_fetch", "on")

    class Broken(Nse):
        async def nse_holidays(self):
            raise RuntimeError("a bug")

    assert await calendar_jobs.run_nse_calendar_job(db_session_factory, source=Broken()) is None


async def test_check_now_reads_the_list_and_says_what_it_did(client, admin, db_session_factory):
    from src.api.routes.nse_calendar import get_holiday_sources
    from src.main import app

    nse = Nse()
    today = datetime.now(calendar_jobs.IST).date()
    # NSE's page, moved to this year, so the test does not depend on the day it runs.
    days = [date(today.year, m, 10) for m in range(1, 13)]
    nse.master["CM"] = [
        {
            "tradingDate": d.strftime("%d-%b-%Y"),
            "weekDay": d.strftime("%A"),
            "description": f"H{d.month}",
        }
        for d in days
    ]  # fmt: skip
    nse.circulars = {"data": []}
    app.dependency_overrides[get_holiday_sources] = lambda: nse
    try:
        resp = await client.post(f"{BASE}/check", headers=admin)
    finally:
        del app.dependency_overrides[get_holiday_sources]

    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert resp.json()["summary"].startswith(f"Read NSE's holiday list for {today.year}: ")
    calendar = await _calendar(client, admin, today.year)
    assert calendar["nse"]["read_at"] is not None and calendar["nse"]["problem"] is None
    async with db_session_factory() as db:
        checked = await db.execute(select(AuditLog).where(AuditLog.action == "nse_holiday.checked"))
        assert len(checked.scalars().all()) == 1


async def test_only_an_administrator_checks_or_changes(client, make_user):
    await make_user("pm@example.com", PASSWORD, Role.PORTFOLIO_MANAGER)
    login = await client.post(
        "/api/v1/auth/login", json={"email": "pm@example.com", "password": PASSWORD}
    )
    pm = {"Authorization": f"Bearer {login.json()['access_token']}"}

    body = {"date": "2027-03-22", "name": "Holi"}
    assert (await client.post(f"{BASE}/check", headers=pm)).status_code == 403
    assert (await client.put(f"{BASE}/2027-03-22", json=body, headers=pm)).status_code == 403


async def test_the_calendar_shows_the_muhurat_day_and_where_the_list_was_read(
    client, admin, db_session_factory
):
    await _check(db_session_factory, Nse())

    calendar = await _calendar(client, admin)

    assert calendar["nse"]["muhurat"] == "2027-10-29"
    assert calendar["nse"]["list_url"].endswith("CMTR78111.pdf")
    assert {h["origin"] for h in calendar["holidays"]} == {"built_in", "nse"}
    assert all(h["on_nse_list"] for h in calendar["holidays"])
    async with db_session_factory() as db:
        assert (await db.execute(select(MarketDataProvenance))).scalars().one().status == "success"
