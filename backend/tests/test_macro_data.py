"""Released macro figures from MOSPI, past MPC decisions from RBI, and the dates entered in
Settings (gap G28).

MOSPI's rows below are made up in the shape its API has (checked 2026-12-05): it filters by year
only and pages at 200 rows. RBI's page is its own, of 2 January 2027: the newest ten papers, with
each meeting's resolution among them.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from src.agents.tools import company_data
from src.core.roles import Role
from src.data.macro import (
    RBI_STATEMENTS_PAGE,
    MacroRefreshResult,
    MacroSourceError,
    MacroSources,
    PolicyMeeting,
    cpi_readings,
    iip_readings,
    indicator_summary,
    policy_meetings,
    refresh_macro,
)
from src.models.audit_log import AuditLog
from src.models.macro import MacroEvent, MacroIndicator
from src.models.market_data_provenance import MarketDataProvenance
from src.orchestration import fundamentals_jobs

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]  # fmt: skip


def cpi_row(year, month, inflation, *, sector="Combined", state="All India", group="General"):
    return {
        "baseyear": "2012",
        "year": year,
        "month": month,
        "state": state,
        "sector": sector,
        "group": group,
        "subgroup": f"{group}-Overall",
        "index": "198.0",
        "inflation": inflation,
        "status": "F",
    }


def iip_row(year, month, growth, *, kind="General", category="General"):
    return {
        "base_year": "2022-23",
        "year": year,
        "month": month,
        "type": kind,
        "category": category,
        "sub_category": "",
        "index": "126.3",
        "growth_rate": growth,
    }


def test_only_the_all_india_combined_general_cpi_is_read():
    rows = [
        cpi_row(2025, "December", "1.33"),
        cpi_row(2025, "December", "0.76", sector="Rural"),
        cpi_row(2025, "December", "9.99", state="Kerala"),
        cpi_row(2025, "December", "-3.03", group="Consumer Food Price"),
        cpi_row(2025, "Smarch", "1.00"),
    ]

    assert [(r.period, r.value, r.base_year) for r in cpi_readings(rows)] == [
        (date(2025, 12, 1), Decimal("1.33"), "2012")
    ]


def test_only_the_general_iip_is_read():
    rows = [iip_row(2026, "October", "13.2"), iip_row(2026, "October", "4.6", kind="Sectoral")]

    assert [(r.period, r.value) for r in iip_readings(rows)] == [
        (date(2026, 10, 1), Decimal("13.2"))
    ]


RBI_PAGE = (
    Path(__file__).parent / "fixtures" / "calendars" / "rbi_monetary_policy_statements.html"
).read_text(encoding="utf-8")
PAPERS = "https://www.rbi.org.in/press-releases/monetary-policy-statement-2026-27-resolution-"


def test_each_mpc_resolution_is_dated_its_last_day_once_with_a_link_to_it():
    meetings = policy_meetings(RBI_PAGE)

    assert [(m.day, m.title) for m in meetings] == [
        (
            date(2026, 10, 7),
            "Resolution of the Monetary Policy Committee (MPC) October 5 to 7, 2026",
        ),
        (
            date(2026, 12, 4),
            "Resolution of the Monetary Policy Committee (MPC) December 2 to 4, 2026",
        ),
    ]
    assert meetings[1].url == f"{PAPERS}monetary-policy-committee-december-2-4-2026-64116"
    assert str(meetings[0].url).startswith(PAPERS)


def test_a_meeting_that_runs_into_the_next_month_is_dated_in_that_month():
    [_, meeting] = policy_meetings(RBI_PAGE.replace("December 2 to 4", "November 30 to December 2"))

    assert meeting.day == date(2026, 12, 2)


# ---- fetching ----


def sources(
    *,
    cpi: dict[int, list[dict]] | None = None,
    iip: dict[int, list[dict]] | None = None,
    rbi: httpx.Response | None = None,
    seen: list[str] | None = None,
    pages_of: int = 1,
) -> MacroSources:
    """MOSPI pages each year's rows `pages_of` rows to a page, as its API does at 200."""

    def page(rows, number):
        chunk = rows[(number - 1) * pages_of : number * pages_of] if rows else []
        total = max(1, -(-len(rows) // pages_of)) if rows else 1
        return httpx.Response(200, json={"data": chunk, "meta_data": {"totalPages": total}})

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        query = {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}
        if "getCPIIndex" in request.url.path:
            return page((cpi or {}).get(int(query["year"]), []), int(query["page"]))
        if "getIIPMonthly" in request.url.path:
            return page((iip or {}).get(int(query["year"]), []), int(query["page"]))
        return rbi or httpx.Response(200, text=RBI_PAGE)

    return MacroSources(transport=httpx.MockTransport(handle))


async def test_a_year_of_cpi_stops_paging_once_all_twelve_months_are_found():
    rows = [cpi_row(2025, m, "1.0") for m in reversed(MONTHS)] + [
        cpi_row(2025, "January", "1.0", sector="Rural")
    ] * 5
    seen: list[str] = []
    async with sources(cpi={2025: rows}, seen=seen, pages_of=4) as source:
        readings = await source.cpi(2025)

    assert len(readings) == 12
    assert len(seen) == 3  # the twelve months are in the first three pages of five


async def test_mospi_refusing_is_an_error_the_run_records(db_session_factory):
    def refuse(request):
        if "mospi" in str(request.url):
            return httpx.Response(400, json={"message": "Limit cannot be greater than 200"})
        return httpx.Response(200, text=RBI_PAGE)

    async with (
        db_session_factory() as db,
        MacroSources(transport=httpx.MockTransport(refuse)) as source,
    ):
        result = await refresh_macro(db, sources=source, today=date(2026, 12, 5))

    assert sorted(result.failed) == ["cpi", "iip"] and result.meetings == 2
    async with db_session_factory() as db:
        run = (await db.execute(select(MarketDataProvenance))).scalar_one()
    assert (run.pipeline, run.status) == ("macro_data", "partial")


async def test_rbi_turning_the_request_away_is_recorded_and_the_figures_still_come(
    db_session_factory,
):
    refusal = httpx.Response(200, text="<html><title>Request Rejected</title></html>")
    source = sources(iip={2026: [iip_row(2026, "October", "13.2")]}, rbi=refusal)
    async with db_session_factory() as db, source:
        result = await refresh_macro(db, sources=source, today=date(2026, 12, 5))

    assert result.failed == {"rbi": "RBI turned the request away"} and result.readings == 1
    async with db_session_factory() as db:
        run = (await db.execute(select(MarketDataProvenance))).scalar_one()
    assert (run.status, run.error_message) == ("partial", "rbi: RBI turned the request away")


async def test_a_resolution_on_rbis_home_page_is_not_read_as_the_policy_page():
    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=RBI_PAGE)
        return httpx.Response(302, headers={"location": "https://www.rbi.org.in/"})

    async with MacroSources(transport=httpx.MockTransport(moved)) as source:
        with pytest.raises(MacroSourceError, match="no longer at its address"):
            await source.policy_meetings()


async def test_statements_without_a_decision_are_an_error_and_not_no_decisions():
    page = RBI_PAGE.replace("Resolution of the", "Outcome of the")
    async with sources(rbi=httpx.Response(200, text=page)) as source:
        with pytest.raises(MacroSourceError, match="list no decision that can be read"):
            await source.policy_meetings()


async def test_a_decision_whose_page_rbi_moved_gets_the_new_address(db_session_factory):
    """The links of RBI's old website all lead to the home page of the new one."""
    title = "Resolution of the Monetary Policy Committee (MPC) December 2 to 4, 2026"
    old = "https://www.rbi.org.in/scripts/BS_PressReleaseDisplay.aspx?prid=64116"
    async with db_session_factory() as db:
        db.add(
            MacroEvent(
                day=date(2026, 12, 4), kind="rbi_policy", title=title, source="rbi", source_url=old
            )
        )
        await db.commit()
    seen: list[str] = []
    async with db_session_factory() as db, sources(seen=seen) as source:
        await refresh_macro(db, sources=source, today=date(2027, 1, 2))

    assert RBI_STATEMENTS_PAGE in seen
    async with db_session_factory() as db:
        events = (await db.execute(select(MacroEvent).order_by(MacroEvent.day))).scalars().all()
    assert [e.day for e in events] == [date(2026, 10, 7), date(2026, 12, 4)]
    assert events[1].title == title and (events[1].source_url or "").startswith(PAPERS)


async def _indicators(db_session_factory):
    async with db_session_factory() as db:
        rows = (await db.execute(select(MacroIndicator))).scalars().all()
    return {(r.indicator, r.period): r.value for r in rows}


async def test_a_run_stores_figures_and_meetings_and_a_revision_replaces_the_figure(
    db_session_factory,
):
    first = sources(
        cpi={2025: [cpi_row(2025, "December", "1.33")]},
        iip={2026: [iip_row(2026, "October", "13.2")]},
    )
    revised = sources(
        cpi={2025: [cpi_row(2025, "December", "1.40")]},
        iip={2026: [iip_row(2026, "October", "13.2")]},
    )
    for source in (first, revised):
        async with db_session_factory() as db, source:
            await refresh_macro(db, sources=source, today=date(2026, 12, 5))

    assert await _indicators(db_session_factory) == {
        ("cpi_inflation", date(2025, 12, 1)): Decimal("1.40"),
        ("iip_growth", date(2026, 10, 1)): Decimal("13.20"),
    }
    async with db_session_factory() as db:
        events = (await db.execute(select(MacroEvent))).scalars().all()
    assert sorted((e.day, e.source) for e in events) == [
        (date(2026, 10, 7), "rbi"),
        (date(2026, 12, 4), "rbi"),
    ]


async def test_last_years_cpi_is_not_fetched_again_once_all_twelve_months_are_held(
    db_session_factory,
):
    full_year = {2025: [cpi_row(2025, m, "1.0") for m in MONTHS]}
    asked: list[str] = []
    for _ in range(2):
        seen: list[str] = []
        async with db_session_factory() as db, sources(cpi=full_year, seen=seen) as source:
            await refresh_macro(db, sources=source, today=date(2026, 12, 5))
        asked.append(",".join(u for u in seen if "getCPIIndex" in u and "year=2025" in u))

    assert asked[0] and not asked[1]


async def test_an_old_newest_figure_is_called_stale(db_session_factory):
    async with db_session_factory() as db:
        db.add_all(
            [
                MacroIndicator(
                    indicator="cpi_inflation",
                    period=date(2025, 12, 1),
                    value=Decimal("1.33"),
                    base_year="2012",
                    source="mospi",
                ),
                MacroIndicator(
                    indicator="iip_growth",
                    period=date(2026, 10, 1),
                    value=Decimal("13.2"),
                    base_year="2022-23",
                    source="mospi",
                ),
            ]
        )
        await db.commit()
        summary = await indicator_summary(db, date(2026, 12, 5))

    assert [(s.indicator, s.stale) for s in summary] == [
        ("cpi_inflation", True),
        ("iip_growth", False),
    ]


async def test_the_job_fetches_at_most_once_a_day(db_session_factory, monkeypatch):
    runs: list[date] = []

    async def fake_refresh(db, *, sources, today):
        runs.append(today)
        db.add(
            MarketDataProvenance(
                pipeline="macro_data", source="t", status="success", started_at=datetime.now(UTC)
            )
        )
        await db.commit()
        return MacroRefreshResult(readings=0, meetings=0, failed={})

    async def no_dates(*args, **kwargs):  # the coming dates: test_macro_dates.py
        return None

    monkeypatch.setattr(fundamentals_jobs, "refresh_macro", fake_refresh)
    monkeypatch.setattr(fundamentals_jobs, "run_economic_dates", no_dates)
    now = datetime.now(UTC)
    for moment in (now, now + timedelta(hours=2), now + timedelta(days=1)):
        await fundamentals_jobs.run_macro_job(db_session_factory, sources=object(), now=moment)

    assert len(runs) == 2


# ---- Settings > Economic calendar ----


async def _login(client, make_user, role, email):
    await make_user(email, "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_an_administrator_adds_and_removes_an_upcoming_date_and_each_is_audited(
    client, make_user, db_session_factory
):
    admin = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR, "admin@example.com")
    day = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    body = {"day": day, "kind": "rbi_policy", "title": "MPC meeting (decision day)"}

    added = await client.post("/api/v1/settings/macro-events", json=body, headers=admin)
    again = await client.post("/api/v1/settings/macro-events", json=body, headers=admin)
    listed = (await client.get("/api/v1/market-data/macro", headers=admin)).json()
    removed = await client.delete(
        f"/api/v1/settings/macro-events/{added.json()['id']}", headers=admin
    )
    repeat = await client.delete(
        f"/api/v1/settings/macro-events/{added.json()['id']}", headers=admin
    )

    assert added.status_code == 201 and added.json()["upcoming"] is True
    assert added.json()["added_by"] == "admin@example.com"
    assert again.status_code == 409
    assert [e["title"] for e in listed["events"]] == ["MPC meeting (decision day)"]
    assert (removed.status_code, repeat.status_code) == (200, 404)
    async with db_session_factory() as db:
        actions = (
            (await db.execute(select(AuditLog.action).where(AuditLog.action.like("macro_event.%"))))
            .scalars()
            .all()
        )
    assert actions == ["macro_event.added", "macro_event.removed"]


async def test_a_meeting_a_person_removed_is_not_brought_back_by_the_next_fetch(
    client, make_user, db_session_factory
):
    admin = await _login(client, make_user, Role.SYSTEM_ADMINISTRATOR, "admin@example.com")

    class Rbi(MacroSources):
        async def cpi(self, year):
            return []

        async def iip(self, year):
            return []

        async def policy_meetings(self):
            return [PolicyMeeting(date(2026, 12, 4), "MPC", None)]

    async def fetch() -> list[MacroEvent]:
        async with Rbi() as sources, db_session_factory() as db:
            await refresh_macro(db, sources=sources, today=date(2026, 12, 25))
            return list((await db.execute(select(MacroEvent))).scalars())

    [event] = await fetch()
    response = await client.delete(f"/api/v1/settings/macro-events/{event.id}", headers=admin)

    assert response.status_code == 200
    assert await fetch() == []


@pytest.mark.parametrize("role", [Role.RISK_MANAGER, Role.READ_ONLY_AUDITOR])
async def test_only_an_administrator_changes_the_calendar(client, make_user, role):
    headers = await _login(client, make_user, role, "someone@example.com")
    body = {"day": "2027-02-05", "kind": "rbi_policy", "title": "MPC meeting"}

    response = await client.post("/api/v1/settings/macro-events", json=body, headers=headers)

    assert response.status_code == 403


# ---- what the macro agent and the pipeline see ----


async def test_the_skill_says_when_no_upcoming_date_is_entered_and_when_a_figure_is_old(
    db_session_factory, monkeypatch
):
    monkeypatch.setattr(company_data, "session_factory", lambda: db_session_factory)
    async with db_session_factory() as db:
        db.add(
            MacroIndicator(
                indicator="cpi_inflation",
                period=date(2025, 12, 1),
                value=Decimal("1.33"),
                base_year="2012",
                source="mospi",
            )
        )
        await db.commit()

    seen = await company_data.macro_calendar_read({})

    assert seen["indicators"][0]["month"] == "2025-12" and seen["indicators"][0]["stale"]
    assert "no upcoming macro dates are entered" in seen["gap"]
    assert "December 2025, which is old" in seen["gap"]
