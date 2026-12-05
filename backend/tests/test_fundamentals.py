"""Company results from NSE's integrated filings, and the valuation worked out from them (gap G28).

The filings below are made up, in the shape NSE's XBRL has (checked against real filings on
2026-12-05): a quarter context, a year-to-date context beside it, and dimensional contexts (a
segment, an expense line) that must not be mistaken for the company's own figures.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pandas as pd
import pytest
from sqlalchemy import select

from src.agents.tools import company_data
from src.core.config import get_settings
from src.core.roles import Role
from src.data import lake
from src.data.fundamentals import (
    FundamentalsError,
    NseFilings,
    RefreshResult,
    financials_filings,
    parse_results_xbrl,
    quarters_for,
    refresh_fundamentals,
    trailing_eps,
    valuation_for,
)
from src.models.company_fundamentals import CompanyFundamentals
from src.models.market_data_provenance import MarketDataProvenance
from src.orchestration import fundamentals_jobs


def _context(cid: str, start: str, end: str, dimension: str = "") -> str:
    segment = f"<xbrli:segment>{dimension}</xbrli:segment>" if dimension else ""
    return (
        f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>'
        f"{segment}</xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>"
        f"<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>"
    )


def _fact(tag: str, context: str, value: str, unit: str = "INR") -> str:
    return (
        f'<in-capmkt:{tag} contextRef="{context}" unitRef="{unit}" decimals="-5">'
        f"{value}</in-capmkt:{tag}>"
    )


def filing(
    *,
    quarter=("2026-07-01", "2026-09-30"),
    year_start="2026-04-01",
    bank=False,
    nature="Consolidated",
    eps="19.32",
    extra="",
) -> str:
    q_start, q_end = quarter
    if bank:
        figures = (
            _fact("Income", "OneD", "1293586900000")
            + _fact("ProfitLossForThePeriod", "OneD", "207000300000")
            + _fact("BasicEarningsPerShareAfterExtraordinaryItems", "OneD", eps, "INRPerShare")
            + _fact("Income", "FourD", "2624690500000")
        )
    else:
        figures = (
            _fact("RevenueFromOperations", "OneD", "492440000000")
            + _fact("Income", "OneD", "500920000000")
            + _fact("ProfitLossForPeriod", "OneD", "78380000000")
            + _fact(
                "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                "OneD",
                eps,
                "INRPerShare",
            )
            + _fact("RevenueFromOperations", "FourD", "974540000000")
            + _fact("RevenueFromOperations", "Seg1D", "1")
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><xbrli:xbrl xmlns:xbrli="x" xmlns:in-capmkt="y">'
        + _context("OneD", q_start, q_end)
        + _context("OneI", q_end, q_end)
        + _context("FourD", year_start, q_end)
        + _context("Seg1D", q_start, q_end, "<xbrldi:explicitMember>Seg</xbrldi:explicitMember>")
        + _fact("Symbol", "OneD", "INFY", "")
        + _fact("NatureOfReportStandaloneConsolidated", "OneD", nature, "")
        + _fact("WhetherResultsAreAuditedOrUnaudited", "OneD", "Audited", "")
        + _fact("PaidUpValueOfEquityShareCapital", "OneD", "20260000000")
        + _fact("FaceValueOfEquityShareCapital", "OneD", "5", "INRPerShare")
        + figures
        + extra
        + "</xbrli:xbrl>"
    )


# ---- reading a filing ----


def test_the_quarter_is_read_not_the_year_to_date_or_a_segment():
    result = parse_results_xbrl(filing().encode())

    assert (result.period_start, result.period_end) == (date(2026, 7, 1), date(2026, 9, 30))
    assert result.revenue == Decimal("492440000000")
    assert result.revenue_basis == "revenue_from_operations"
    assert result.net_profit == Decimal("78380000000")
    assert result.eps_basic == Decimal("19.32")
    assert (result.consolidated, result.audited, result.symbol) == (True, True, "INFY")
    assert result.share_count == Decimal(4_052_000_000)  # paid-up capital over face value


def test_a_banks_results_use_total_income_and_its_own_profit_and_eps_lines():
    result = parse_results_xbrl(filing(bank=True, eps="13.43"))

    assert result.revenue == Decimal("1293586900000")
    assert result.revenue_basis == "total_income"
    assert result.net_profit == Decimal("207000300000")
    assert result.eps_basic == Decimal("13.43")


def test_a_figure_the_filing_does_not_carry_is_left_out_not_estimated():
    document = filing().replace(
        "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "X"
    )

    assert parse_results_xbrl(document).eps_basic is None


@pytest.mark.parametrize(
    "declaration",
    ['<!DOCTYPE x [<!ENTITY a "b">]>', '<!ENTITY lol "lol">'],
)
def test_a_filing_that_declares_entities_is_refused(declaration):
    document = filing().replace("<xbrli:xbrl", declaration + "<xbrli:xbrl", 1)

    with pytest.raises(FundamentalsError, match="DTD or entities"):
        parse_results_xbrl(document)


def test_a_document_without_a_quarter_is_refused():
    with pytest.raises(FundamentalsError, match="quarter-long"):
        parse_results_xbrl(filing(quarter=("2026-04-01", "2026-09-30")))


# ---- NSE's list of filings ----


def _row(quarter: str, *, kind="Integrated Filing- Financials", nature="Consolidated", url=None):
    return {
        "type": kind,
        "qe_Date": quarter,
        "consolidated": nature,
        "audited": "Un-Audited",
        "broadcast_Date": "17-Oct-2026 17:47:13",
        "xbrl": url or f"https://nsearchives.nseindia.in/corporate/xbrl/{quarter}-{nature}.xml",
    }


def test_one_filing_per_quarter_consolidated_first_newest_first():
    rows = [
        _row("30-JUN-2026", nature="Standalone"),
        _row("30-JUN-2026"),
        _row("30-SEP-2026", nature="Standalone"),  # the only one for that quarter
        _row("30-SEP-2026", kind="Integrated Filing- Governance", nature=None),
        _row("31-MAR-2026", url="https://elsewhere.example/a.xml"),  # not NSE's archive
    ]

    filings = financials_filings("HDFCBANK", rows)

    assert [(f.quarter_end, f.consolidated) for f in filings] == [
        (date(2026, 9, 30), False),
        (date(2026, 6, 30), True),
    ]
    assert filings[0].audited is False
    assert filings[0].filed_at == datetime(2026, 10, 17, 12, 17, 13, tzinfo=UTC)


# ---- fetching and storing ----


def nse(responses: dict[str, httpx.Response], seen: list[str] | None = None) -> NseFilings:
    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        for prefix, response in responses.items():
            if url.startswith(prefix):
                return response
        return httpx.Response(200, text="<html>listing page</html>")

    return NseFilings(transport=httpx.MockTransport(handle))


LIST = "https://www.nseindia.com/api/integrated-filing-results"
ARCHIVE = "https://nsearchives.nseindia.in/corporate/xbrl/"


def _listing(*quarters: str) -> httpx.Response:
    return httpx.Response(200, json={"data": [_row(q) for q in quarters]})


QUARTERS = {
    "30-SEP-2026": ("2026-07-01", "2026-09-30"),
    "30-JUN-2026": ("2026-04-01", "2026-06-30"),
    "31-MAR-2026": ("2026-01-01", "2026-03-31"),
    "31-DEC-2025": ("2025-10-01", "2025-12-31"),
}


def _archive() -> dict[str, httpx.Response]:
    return {
        f"{ARCHIVE}{q}-Consolidated.xml": httpx.Response(
            200, content=filing(quarter=span, year_start=span[0]).encode()
        )
        for q, span in QUARTERS.items()
    }


async def _rows(db_session_factory):
    async with db_session_factory() as db:
        return (await db.execute(select(CompanyFundamentals))).scalars().all()


async def test_a_run_stores_each_new_quarter_once_and_records_itself(db_session_factory):
    seen: list[str] = []
    responses = {f"{LIST}?index=equities&symbol=INFY": _listing(*QUARTERS), **_archive()}
    async with db_session_factory() as db, nse(responses, seen) as source:
        first = await refresh_fundamentals(db, ["INFY"], source=source)
    async with db_session_factory() as db, nse(responses) as source:
        second = await refresh_fundamentals(db, ["INFY"], source=source)

    assert (first.stored, second.stored) == (4, 0)
    assert seen[0].startswith("https://www.nseindia.com/companies-listing")  # cookies first
    rows = await _rows(db_session_factory)
    assert {r.period_end for r in rows} == {
        date(2026, 9, 30),
        date(2026, 6, 30),
        date(2026, 3, 31),
        date(2025, 12, 31),
    }
    assert all(r.source == "nse_integrated_filing" and r.consolidated for r in rows)
    async with db_session_factory() as db:
        runs = (await db.execute(select(MarketDataProvenance))).scalars().all()
    assert [(r.pipeline, r.status, r.rows_ingested) for r in runs] == [
        ("fundamentals", "success", 4),
        ("fundamentals", "success", 0),
    ]


async def test_a_symbol_nse_refuses_is_noted_and_the_others_still_fetched(db_session_factory):
    responses = {
        f"{LIST}?index=equities&symbol=INFY": _listing("30-SEP-2026"),
        f"{LIST}?index=equities&symbol=BLOCKED": httpx.Response(403, text="Access Denied"),
        **_archive(),
    }
    async with db_session_factory() as db, nse(responses) as source:
        result = await refresh_fundamentals(db, ["BLOCKED", "INFY"], source=source)

    assert result.stored == 1
    assert list(result.failed) == ["BLOCKED"] and "403" in result.failed["BLOCKED"]
    async with db_session_factory() as db:
        run = (await db.execute(select(MarketDataProvenance))).scalar_one()
    assert (run.status, run.details) == ("partial", {"failed": ["BLOCKED"]})


async def test_a_filing_for_another_quarter_than_listed_is_not_stored(db_session_factory):
    responses = {
        f"{LIST}?index=equities&symbol=INFY": _listing("30-SEP-2026"),
        f"{ARCHIVE}30-SEP-2026-Consolidated.xml": httpx.Response(
            200, content=filing(quarter=("2026-04-01", "2026-06-30")).encode()
        ),
    }
    async with db_session_factory() as db, nse(responses) as source:
        result = await refresh_fundamentals(db, ["INFY"], source=source)

    assert result.stored == 0 and "not 2026-09-30" in result.failed["INFY"]
    assert await _rows(db_session_factory) == []


# ---- valuation ----


def _quarter(
    end: date, eps: str | None, *, consolidated=True, shares: Decimal | None = None
) -> CompanyFundamentals:
    return CompanyFundamentals(
        symbol="INFY",
        period_start=end - timedelta(days=90),
        period_end=end,
        consolidated=consolidated,
        revenue=Decimal(1),
        revenue_basis="revenue_from_operations",
        net_profit=Decimal(1),
        eps_basic=None if eps is None else Decimal(eps),
        share_count=shares,
        source="nse_integrated_filing",
        filing_url="https://nsearchives.nseindia.in/x.xml",
    )


ENDS = [date(2026, 9, 30), date(2026, 6, 30), date(2026, 3, 31), date(2025, 12, 31)]


@pytest.mark.parametrize(
    ("quarters", "gap"),
    [
        ([_quarter(e, "19") for e in ENDS[:3]], "only 3 quarter(s)"),
        (
            [_quarter(ENDS[0], "19", consolidated=False)] + [_quarter(e, "19") for e in ENDS[1:]],
            "mix",
        ),
        (
            [_quarter(e, "19") for e in (ENDS[0], ENDS[1], ENDS[3], date(2025, 9, 30))],
            "consecutive",
        ),
        ([_quarter(e, None if e == ENDS[2] else "19") for e in ENDS], "no EPS"),
    ],
)
def test_trailing_eps_needs_four_consecutive_quarters_on_one_basis(quarters, gap):
    trailing = trailing_eps(quarters)

    assert (trailing.eps, trailing.quarters) == (None, []) and gap in trailing.gap


def test_across_a_bonus_each_eps_is_restated_to_the_newest_share_count():
    # A 1:1 bonus between the second and third quarters: the share count doubles, EPS halves.
    shares = (Decimal(15_400), Decimal(15_400), Decimal(7_700), Decimal(7_700))
    eps = ("13", "12.5", "26", "25")
    quarters = [_quarter(e, q, shares=n) for e, q, n in zip(ENDS, eps, shares, strict=True)]

    trailing = trailing_eps(quarters)

    assert trailing.eps == Decimal("51.0000")  # 13 + 12.5 + 26/2 + 25/2, not 76.5
    assert "2026-03-31, 2025-12-31 is restated" in trailing.note


def test_a_few_options_exercised_are_not_a_bonus():
    shares = (Decimal(10_100), Decimal(10_060), Decimal(10_030), Decimal(10_000))
    quarters = [_quarter(e, "19", shares=n) for e, n in zip(ENDS, shares, strict=True)]

    trailing = trailing_eps(quarters)

    assert (trailing.eps, trailing.note) == (Decimal(76), None)


def test_across_a_bonus_without_the_share_counts_there_is_no_trailing_eps():
    shares = (Decimal(15_400), None, Decimal(7_700), Decimal(7_700))
    quarters = [_quarter(e, "13", shares=n) for e, n in zip(ENDS, shares, strict=True)]

    trailing = trailing_eps(quarters)

    assert trailing.eps is None and "cannot be put on one footing" in trailing.gap


def _close(the_lake, closes: dict[date, float], source: str | None = "zerodha"):
    days = sorted(closes)
    frame = pd.DataFrame(
        {
            "open": [closes[d] for d in days],
            "high": [closes[d] for d in days],
            "low": [closes[d] for d in days],
            "close": [closes[d] for d in days],
            "volume": 1000,
        },
        index=pd.DatetimeIndex(days),
    )
    if source:
        frame["source"] = source
    lake.write_daily_bars(the_lake, "INFY", frame)


async def _store(db_session_factory, quarters):
    async with db_session_factory() as db:
        db.add_all(quarters)
        await db.commit()


async def test_pe_and_earnings_yield_from_the_last_four_quarters_and_the_lakes_close(
    db_session_factory, tmp_path
):
    await _store(
        db_session_factory,
        [
            _quarter(e, eps)
            for e, eps in zip(ENDS, ("19.32", "19.19", "17.50", "18.00"), strict=True)
        ],
    )
    _close(tmp_path, {date(2026, 12, 3): 1480.0, date(2026, 12, 4): 1485.6})

    async with db_session_factory() as db:
        valuation = await valuation_for(db, "INFY", lake_root=tmp_path, today=date(2026, 12, 5))

    assert valuation.trailing_eps == Decimal("74.01")
    assert valuation.eps_quarters == ENDS
    assert (valuation.close, valuation.close_date) == (Decimal("1485.6"), date(2026, 12, 4))
    assert valuation.pe == Decimal("20.07")  # 1485.6 / 74.01
    assert valuation.earnings_yield_pct == Decimal("4.98")
    assert valuation.gap is None


async def test_no_pe_for_a_loss_or_without_a_real_close(db_session_factory, tmp_path):
    await _store(db_session_factory, [_quarter(e, "-2") for e in ENDS])
    _close(tmp_path, {date(2026, 12, 4): 100.0})
    async with db_session_factory() as db:
        loss = await valuation_for(db, "INFY", lake_root=tmp_path, today=date(2026, 12, 5))
        no_close = await valuation_for(
            db, "INFY", lake_root=tmp_path / "empty", today=date(2026, 12, 5)
        )

    assert loss.pe is None and "not positive" in loss.gap
    assert no_close.close is None and no_close.pe is None


async def test_both_bases_held_the_consolidated_quarter_is_the_one_shown(db_session_factory):
    await _store(
        db_session_factory,
        [_quarter(ENDS[0], "10", consolidated=False), _quarter(ENDS[0], "19")],
    )

    async with db_session_factory() as db:
        shown = await quarters_for(db, "INFY")

    assert [(q.consolidated, q.eps_basic) for q in shown] == [(True, Decimal("19"))]


# ---- the job, the skills, the routes, Agent Fleet ----


async def test_the_job_fetches_weekly_or_at_once_for_a_symbol_with_nothing(
    db_session_factory, monkeypatch
):
    calls: list[list[str]] = []

    async def fake_refresh(db, symbols, *, source):
        calls.append(list(symbols))
        db.add(
            MarketDataProvenance(
                pipeline="fundamentals",
                source="t",
                status="success",
                started_at=datetime.now(UTC),
            )
        )
        await db.commit()
        return RefreshResult(symbols=len(symbols), stored=0, failed={})

    async def subscribed(_factory):
        return ["INFY", "TCS"]

    monkeypatch.setattr(fundamentals_jobs, "refresh_fundamentals", fake_refresh)
    await _store(db_session_factory, [_quarter(ENDS[0], "19")])  # INFY has a quarter
    now = datetime.now(UTC)

    await fundamentals_jobs.run_fundamentals_job(db_session_factory, subscribed, filings=object())
    await fundamentals_jobs.run_fundamentals_job(db_session_factory, subscribed, filings=object())
    await fundamentals_jobs.run_fundamentals_job(
        db_session_factory, subscribed, filings=object(), now=now + timedelta(days=7)
    )

    # First run: nothing fetched before, so all. Then only TCS, which still has none. A week on,
    # all again.
    assert calls == [["INFY", "TCS"], ["TCS"], ["INFY", "TCS"]]


async def test_the_skills_read_what_is_stored_and_say_what_is_missing(
    db_session_factory, monkeypatch, tmp_path
):
    monkeypatch.setattr(company_data, "session_factory", lambda: db_session_factory)
    monkeypatch.setattr(get_settings(), "data_lake_path", str(tmp_path))
    await _store(db_session_factory, [_quarter(e, "19") for e in ENDS])
    _close(tmp_path, {datetime.now(UTC).date() - timedelta(days=1): 760.0})

    held = await company_data.fundamentals_read({"symbol": "infy"})
    missing = await company_data.fundamentals_read({"symbol": "NOPE"})
    valued = await company_data.valuation_read({"symbol": "INFY"})

    assert held["gap"] is None and len(held["quarters"]) == 4
    assert held["quarters"][0]["eps_basic_inr"] == "19.0000"
    assert held["quarters"][0]["source"] == "nse_integrated_filing"
    assert missing["quarters"] == [] and "no results are held for NOPE" in missing["gap"]
    assert (valued["trailing_eps_inr"], valued["pe"]) == ("76.0000", "10.00")
    assert json.dumps(valued)  # what an agent gets is plain JSON


async def _login(client, make_user, role=Role.READ_ONLY_AUDITOR, email="reader@example.com"):
    await make_user(email, "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_the_console_reads_a_shares_quarters_and_valuation(
    client, make_user, db_session_factory, monkeypatch, tmp_path
):
    monkeypatch.setattr(get_settings(), "data_lake_path", str(tmp_path))
    await _store(db_session_factory, [_quarter(e, "19") for e in ENDS[:2]])
    headers = await _login(client, make_user)

    coverage = (await client.get("/api/v1/market-data/fundamentals", headers=headers)).json()
    detail = (await client.get("/api/v1/market-data/fundamentals/infy", headers=headers)).json()

    assert coverage["symbols"] == [
        {"symbol": "INFY", "quarters": 2, "newest_quarter": "2026-09-30"}
    ]
    assert coverage["fetch"]["status"] is None  # nothing has run in this database
    assert [q["period_end"] for q in detail["quarters"]] == ["2026-09-30", "2026-06-30"]
    assert detail["valuation"]["pe"] is None
    assert "only 2 quarter(s)" in detail["valuation"]["gap"]


async def test_agent_fleet_says_an_agent_has_data_once_some_is_stored(
    client, make_user, db_session_factory
):
    headers = await _login(client, make_user)

    async def flags():
        body = (await client.get("/api/v1/agents", headers=headers)).json()
        return {a["agent_id"]: a["has_data_source"] for a in body}

    before = await flags()
    await _store(db_session_factory, [_quarter(ENDS[0], "19")])
    after = await flags()

    assert (before["fundamentals-agent"], before["valuation-agent"]) == (False, False)
    assert (after["fundamentals-agent"], after["valuation-agent"]) == (True, True)
    assert after["macro-agent"] is False  # its data is a different fetch


async def test_with_fetching_switched_off_neither_job_calls_out(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "company_data_fetch", "off")

    async def must_not_run(*args, **kwargs):
        raise AssertionError("fetched with company_data_fetch off")

    monkeypatch.setattr(fundamentals_jobs, "refresh_fundamentals", must_not_run)
    monkeypatch.setattr(fundamentals_jobs, "refresh_macro", must_not_run)

    async def subscribed(_factory):
        return ["INFY"]

    await fundamentals_jobs.run_fundamentals_job(db_session_factory, subscribed)
    await fundamentals_jobs.run_macro_job(db_session_factory)
