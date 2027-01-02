"""The coming economic dates, from RBI's meeting schedule and MOSPI's release calendar
(src/data/macro_dates.py). The saved answers are the two sites' own: MOSPI's of 25 December 2026,
RBI's of 2 January 2027."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from src.core.config import get_settings
from src.core.roles import Role
from src.data import macro_dates
from src.data.calendar_sources import CalendarSourceError, CalendarSources
from src.data.macro import MacroSources, refresh_macro
from src.data.macro_dates import refresh_dates
from src.models.audit_log import AuditLog
from src.models.macro import MacroEvent
from src.models.market_data_provenance import MarketDataProvenance
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestration import calendar_jobs

SAVED = Path(__file__).parent / "fixtures" / "calendars"
RBI_PAGE = (SAVED / "rbi_monetary_policy_overview.html").read_text(encoding="utf-8")
MOSPI_TEXT = (SAVED / "mospi_release_calendar_2026_27.txt").read_text(encoding="utf-8")
TODAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 2, 35, tzinfo=UTC)
ADMIN = "macro-admin@example.com"
PASSWORD = "supersecret1"
BASE = "/api/v1/settings/macro-events"


class Sites:
    def __init__(self, rbi: str = RBI_PAGE, mospi: str = MOSPI_TEXT, down: tuple = ()) -> None:
        self.rbi, self.mospi, self.down = rbi, mospi, down

    async def rbi_policy_page(self) -> str:
        if "rbi" in self.down:
            raise CalendarSourceError("RBI answered 503")
        return self.rbi

    async def mospi_calendar(self) -> tuple[bytes, str]:
        if "mospi" in self.down:
            raise CalendarSourceError("MOSPI answered 503")
        return self.mospi.encode(), "https://www.mospi.gov.in/uploads/calendar.pdf"


@pytest.fixture(autouse=True)
def _pdf_as_text(monkeypatch):
    """MOSPI's PDF is two thirds of a megabyte; its text, as the reader gives it, is saved instead.
    (Reading a real PDF is tested with NSE's, in test_official_calendars.py.)"""
    monkeypatch.setattr(macro_dates, "pdf_text", lambda content: content.decode())


async def _refresh(db_session_factory, sites, today=TODAY):
    async with db_session_factory() as db:
        return await refresh_dates(db, sources=sites, today=today, now=NOW)


async def _events(db_session_factory) -> list[tuple[str, str, str]]:
    async with db_session_factory() as db:
        rows = (
            await db.execute(select(MacroEvent).order_by(MacroEvent.day, MacroEvent.kind))
        ).scalars()
        return [(r.day.isoformat(), r.kind, r.source) for r in rows]  # fmt: skip


async def test_both_sources_dates_come_in(db_session_factory):
    outcome = await _refresh(db_session_factory, Sites())

    assert outcome.failed == {} and outcome.listed == {"rbi": 1, "mospi": 9}
    events = await _events(db_session_factory)
    assert ("2027-02-05", "rbi_policy", "rbi") in events
    assert ("2027-01-12", "cpi", "mospi") in events and ("2027-02-26", "gdp", "mospi") in events
    assert len(events) == 10

    again = await _refresh(db_session_factory, Sites())
    assert again.changes == [] and await _events(db_session_factory) == events


async def test_a_moved_meeting_is_moved_and_a_failing_source_keeps_what_it_gave(db_session_factory):
    await _refresh(db_session_factory, Sites())
    moved = RBI_PAGE.replace("February 3, 4 and 5, 2027", "February 8, 9 and 10, 2027")

    outcome = await _refresh(db_session_factory, Sites(rbi=moved, down=("mospi",)))

    assert [(c["what"], c["day"]) for c in outcome.changes] == [
        ("dropped", "2027-02-05"),
        ("added", "2027-02-10"),
    ]
    assert outcome.failed == {"mospi": "MOSPI answered 503"}
    assert sum(1 for e in await _events(db_session_factory) if e[2] == "mospi") == 9
    async with db_session_factory() as db:
        runs = (await db.execute(select(MarketDataProvenance))).scalars().all()
        assert sorted(r.status for r in runs) == ["partial", "success"]


async def test_between_the_years_last_meeting_and_the_next_schedule_nothing_changes(
    db_session_factory,
):
    """After the February meeting RBI's page still has the old year's dates, until March."""
    await _refresh(db_session_factory, Sites(), today=date(2027, 2, 5))
    held = await _events(db_session_factory)

    outcome = await _refresh(db_session_factory, Sites(), today=date(2027, 2, 8))

    assert outcome.failed == {} and outcome.listed["rbi"] == 0
    assert ("2027-02-05", "rbi_policy", "rbi") in held
    assert ("2027-02-05", "rbi_policy", "rbi") in await _events(db_session_factory)


async def test_the_next_years_schedule_comes_in(db_session_factory):
    await _refresh(db_session_factory, Sites(), today=date(2027, 2, 5))
    table = RBI_PAGE[RBI_PAGE.index("<tbody>") : RBI_PAGE.index("</tbody>")]
    days = ("April 5, 6 and 7, 2027", "June 2, 3 and 4, 2027")
    coming = "<tbody>" + "".join(f"<tr> <td>{d}</td></tr>" for d in days)

    outcome = await _refresh(
        db_session_factory, Sites(rbi=RBI_PAGE.replace(table, coming)), today=date(2027, 3, 24)
    )

    assert [(c["what"], c["day"]) for c in outcome.changes if "RBI" in c["name"]] == [
        ("added", "2027-04-07"),
        ("added", "2027-06-04"),
    ]


async def test_rbi_turning_the_app_away_is_said_and_keeps_its_dates(db_session_factory):
    """The whole way, from RBI's answer to the agent's line: it read as "nothing to change"."""

    class Refused(Sites):
        async def rbi_policy_page(self) -> str:
            refusal = httpx.Response(200, text="<html><title>Request Rejected</title></html>")
            site = httpx.MockTransport(lambda _request: refusal)
            async with CalendarSources(site, pause_seconds=0) as sources:
                return await sources.rbi_policy_page()

    await _refresh(db_session_factory, Sites())
    held = await _events(db_session_factory)

    outcome = await _refresh(db_session_factory, Refused())

    assert outcome.failed == {"rbi": "RBI turned the request away"}
    assert outcome.listed == {"mospi": 9} and await _events(db_session_factory) == held
    assert calendar_jobs.dates_in_words(outcome) == (
        "Read the coming economic dates from MOSPI: nothing to change. "
        "Not everything could be read: RBI turned the request away."
    )


async def test_todays_release_stays_when_the_source_no_longer_lists_it(db_session_factory):
    await _refresh(db_session_factory, Sites())

    later = MOSPI_TEXT.replace("12th Jan All India Consumer Price Index", "12th Jan Something else")
    await _refresh(db_session_factory, Sites(mospi=later), today=date(2027, 1, 12))

    assert ("2027-01-12", "cpi", "mospi") in await _events(db_session_factory)


async def test_a_meeting_known_from_the_schedule_gets_its_resolution(db_session_factory):
    async with db_session_factory() as db:
        db.add(
            MacroEvent(
                day=date(2026, 12, 4), kind="rbi_policy", source="rbi",
                title="RBI policy decision (meeting from December 2)",
            )
        )  # fmt: skip
        await db.commit()

        class Rbi(MacroSources):
            async def cpi(self, year):
                return []

            async def iip(self, year):
                return []

            async def policy_meetings(self):
                from src.data.macro import PolicyMeeting

                return [
                    PolicyMeeting(date(2026, 12, 4), "Resolution, December 2 to 4", "https://x")
                ]

        async with Rbi() as sources:
            await refresh_macro(db, sources=sources, today=TODAY)
        [event] = (await db.execute(select(MacroEvent))).scalars()

    assert (event.title, event.source_url) == ("Resolution, December 2 to 4", "https://x")


# ---- what a person decides ----


@pytest.fixture
async def admin(client, make_user) -> dict[str, str]:
    await make_user(ADMIN, PASSWORD, Role.SYSTEM_ADMINISTRATOR)
    resp = await client.post("/api/v1/auth/login", json={"email": ADMIN, "password": PASSWORD})
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _coming(db_session_factory, kind: str, *, days: int = 40, source: str = "mospi") -> str:
    """A date read from a source, `days` from now, and its id."""
    async with db_session_factory() as db:
        event = MacroEvent(
            day=datetime.now(calendar_jobs.IST).date() + timedelta(days=days),
            kind=kind, title=f"{kind} figures", source=source, source_url="https://mospi",
        )  # fmt: skip
        db.add(event)
        await db.commit()
        return str(event.id)


async def _same_date_again(db_session_factory, kind: str, days: int = 40) -> None:
    """The next day's fetch lists the same date once more."""
    day = datetime.now(calendar_jobs.IST).date() + timedelta(days=days)
    async with db_session_factory() as db:
        await macro_dates._apply(
            db,
            "mospi",
            [macro_dates.ComingDate(day, kind, f"{kind} figures")],
            "https://mospi",
            datetime.now(calendar_jobs.IST).date(),
        )
        await db.commit()


async def test_a_removed_date_stays_removed_until_it_is_put_back(client, admin, db_session_factory):
    event_id = await _coming(db_session_factory, "cpi")

    removed = await client.delete(f"{BASE}/{event_id}", headers=admin)
    await _same_date_again(db_session_factory, "cpi")

    assert removed.status_code == 200 and await _events(db_session_factory) == []
    calendar = (await client.get("/api/v1/market-data/macro", headers=admin)).json()
    [left_out] = calendar["left_out"]
    assert (left_out["kind"], left_out["removed_by"]) == ("cpi", ADMIN)

    body = {"day": left_out["day"], "kind": "cpi", "title": left_out["title"]}
    assert (await client.post(BASE, json=body, headers=admin)).status_code == 201
    [event] = await _events(db_session_factory)
    assert event[2] == "mospi"  # the source's again
    calendar = (await client.get("/api/v1/market-data/macro", headers=admin)).json()
    assert calendar["left_out"] == []


async def test_a_changed_date_is_the_persons_and_the_old_one_does_not_come_back(
    client, admin, db_session_factory
):
    event_id = await _coming(db_session_factory, "gdp")
    new_day = (datetime.now(calendar_jobs.IST).date() + timedelta(days=45)).isoformat()

    body = {"day": new_day, "kind": "gdp", "title": "GDP, moved"}
    changed = await client.put(f"{BASE}/{event_id}", json=body, headers=admin)
    await _same_date_again(db_session_factory, "gdp")

    assert changed.status_code == 200 and changed.json()["source"] == "settings"
    assert await _events(db_session_factory) == [(new_day, "gdp", "settings")]
    async with db_session_factory() as db:
        actions = (await db.execute(select(AuditLog.action))).scalars().all()
        assert "macro_event.changed" in actions


async def test_a_change_to_nothing_or_onto_another_date_is_refused(
    client, admin, db_session_factory
):
    first = await _coming(db_session_factory, "cpi")
    await _coming(db_session_factory, "iip")
    listed = (await client.get("/api/v1/market-data/macro", headers=admin)).json()["events"]
    iip = next(e for e in listed if e["kind"] == "iip")

    onto = {"day": iip["day"], "kind": "iip", "title": iip["title"]}
    assert (await client.put(f"{BASE}/{first}", json=onto, headers=admin)).status_code == 409
    gone = "00000000-0000-0000-0000-000000000000"
    assert (await client.put(f"{BASE}/{gone}", json=onto, headers=admin)).status_code == 404


# ---- the job, and "Check now" ----


async def test_the_job_looks_once_a_day_and_credits_the_macro_agent(db_session_factory):
    now = datetime.now(UTC)
    ran = [
        await calendar_jobs.run_economic_dates(db_session_factory, sources=Sites(), now=moment)
        for moment in (now, now + timedelta(hours=3), now + timedelta(days=1))
    ]

    assert [r is not None for r in ran] == [True, False, True]
    async with db_session_factory() as db:
        lines = (await db.execute(select(OrchestratorDecision))).scalars().all()
    assert {(line.agent, line.step) for line in lines} == {("macro-agent", "calendar")}
    assert "from RBI and MOSPI" in lines[0].reason


async def test_a_day_when_neither_answers_is_said_and_tried_again(db_session_factory):
    down = Sites(down=("rbi", "mospi"))
    outcome = await calendar_jobs.run_economic_dates(db_session_factory, sources=down)

    assert outcome is not None and set(outcome.failed) == {"rbi", "mospi"}
    assert await calendar_jobs.run_economic_dates(db_session_factory, sources=Sites()) is not None
    async with db_session_factory() as db:
        reasons = (await db.execute(select(OrchestratorDecision.reason))).scalars().all()
    assert "Could not read the economic dates: RBI answered 503; MOSPI answered 503." in reasons


async def test_check_now_says_what_it_found(client, admin, monkeypatch):
    from src.api.routes.company_data import get_date_sources
    from src.main import app

    app.dependency_overrides[get_date_sources] = lambda: Sites(down=("mospi",))
    try:
        resp = await client.post(f"{BASE}/check", headers=admin)
    finally:
        del app.dependency_overrides[get_date_sources]

    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is False and "MOSPI answered 503" in resp.json()["summary"]
    calendar = (await client.get("/api/v1/market-data/macro", headers=admin)).json()
    assert calendar["dates"]["status"] == "partial" and calendar["dates"]["failed"] == ["mospi"]
    assert calendar["enabled"] is (get_settings().company_data_fetch == "on")
