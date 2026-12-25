"""The F&O universe (src/data/fo_universe.py): NSE's list and lot sizes, NSE Indices' sectors, the
cross-check, and the routes. Offline: the files are trimmed copies in tests/fixtures/fo_universe.
"""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from src.api.routes.fo_universe import get_universe_sources
from src.core.config import get_settings
from src.core.roles import Role
from src.data.fo_universe import (
    ALERT_CROSS_CHECK,
    ALERT_FETCH,
    LIST_SOURCE,
    PIPELINE_LIST,
    PIPELINE_SECTORS,
    SECTOR_SOURCE,
    UniverseFetchError,
    UniverseFormatError,
    cross_check,
    load_lot_file,
    load_sector_file,
    parse_fo_mktlots,
    parse_sector_file,
    refresh_universe,
)
from src.main import app
from src.models.audit_log import AuditLog
from src.models.engine_alert_event import EngineAlertEvent
from src.models.fo_underlying import FoUnderlying
from src.models.market_data_provenance import MarketDataProvenance
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestration.fo_universe_job import run_fo_universe_job

FIXTURES = Path(__file__).parent / "fixtures" / "fo_universe"
LOTS = (FIXTURES / "fo_mktlots_trimmed.csv").read_text(encoding="utf-8")
SECTORS = (FIXTURES / "nifty_total_market_trimmed.csv").read_text(encoding="utf-8")
INDICES = ["BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTY", "NIFTYFPI", "NIFTYNXT50"]
STOCKS = ["BAJAJ-AUTO", "HDFCBANK", "INFY", "M&M", "RELIANCE", "TMPV", "UJJIVANSFB"]
TODAY = date(2026, 12, 7)

ADMIN = "universe-admin@example.com"
PM = "universe-pm@example.com"
PASSWORD = "supersecret1"


# ---- reading the files ----


def test_nse_lot_file_gives_the_indices_then_the_stocks_with_the_nearest_lot_size():
    listed = parse_fo_mktlots(LOTS)

    assert [u.symbol for u in listed if u.kind == "index"] == [
        "NIFTY",
        "BANKNIFTY",
        "MIDCPNIFTY",
        "FINNIFTY",
        "NIFTYFPI",
        "NIFTYNXT50",
    ]
    assert sorted(u.symbol for u in listed if u.kind == "stock") == STOCKS
    by_symbol = {u.symbol: u for u in listed}
    assert (by_symbol["NIFTY"].name, by_symbol["NIFTY"].lot_size) == ("NIFTY 50", 65)
    # the nearest month's lot, not a later one that differs (650 now, 750 from January)
    assert (by_symbol["HDFCBANK"].lot_size, by_symbol["HDFCBANK"].lot_month) == (650, "DEC-26")
    assert by_symbol["M&M"].name == "MAHINDRA & MAHINDRA LTD"


def test_a_lot_file_with_a_byte_order_mark_or_windows_line_ends_reads_the_same():
    assert parse_fo_mktlots("﻿" + LOTS.replace("\n", "\r\n")) == parse_fo_mktlots(LOTS)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("", "empty"),
        (LOTS.replace("UNDERLYING", "UNDERLYING NAME", 1), "UNDERLYING, SYMBOL"),
        (LOTS.replace("DEC-26", "December 2026", 1), "month columns"),
        (
            LOTS.replace("Derivatives on Individual Securities", "Stock derivatives"),
            "layout has changed",
        ),
        (LOTS.replace(",INFY      ,400", ",RELIANCE  ,400"), "listed twice"),
        (LOTS.replace(",INFY      ,400", ",INFY      ,4OO"), "not a whole number"),
        (LOTS.replace(",INFY      ,", ",          ,"), "no usable symbol"),
    ],
)
def test_a_lot_file_laid_out_differently_is_refused_with_the_reason(text, words):
    with pytest.raises(UniverseFormatError, match=words):
        parse_fo_mktlots(text)


def test_the_sector_file_gives_each_constituent_its_industry():
    sectors = parse_sector_file(SECTORS)
    assert sectors["HDFCBANK"] == "Financial Services"
    assert sectors["M&M"] == "Automobile and Auto Components"
    assert "TMPV" not in sectors


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("", "empty"),
        (SECTORS.replace("Industry", "Sector", 1), "Symbol and Industry"),
        ("Company Name,Industry,Symbol,Series,ISIN Code\n", "no symbol"),
    ],
)
def test_a_sector_file_laid_out_differently_is_refused_with_the_reason(text, words):
    with pytest.raises(UniverseFormatError, match=words):
        parse_sector_file(text)


def test_the_cross_check_names_what_each_side_lacks():
    listed = parse_fo_mktlots(LOTS)
    assert cross_check(listed, INDICES + STOCKS, source="broker").agrees
    check = cross_check(listed, [*INDICES, *STOCKS[1:], "ZOMATO"], source="broker")
    assert not check.agrees
    assert check.missing_there == ["BAJAJ-AUTO"] and check.only_there == ["ZOMATO"]


# ---- applying them ----


async def _rows(factory) -> dict[str, FoUnderlying]:
    async with factory() as db:
        return {r.symbol: r for r in (await db.execute(select(FoUnderlying))).scalars().all()}


async def _runs(factory, pipeline: str) -> list[MarketDataProvenance]:
    async with factory() as db:
        query = select(MarketDataProvenance).where(MarketDataProvenance.pipeline == pipeline)
        return list((await db.execute(query)).scalars().all())


async def test_every_stock_gets_its_sector_or_is_unclassified_never_guessed(db_session_factory):
    async with db_session_factory() as db:
        _listed, change = await load_lot_file(db, LOTS, today=TODAY, source=LIST_SOURCE)
        sectors = await load_sector_file(db, SECTORS, today=TODAY, source=SECTOR_SOURCE)
        await db.commit()

    assert (change.indices, change.stocks) == (6, 7)
    assert sectors.unclassified == ["TMPV"] and sectors.classified == 6
    rows = await _rows(db_session_factory)
    assert rows["HDFCBANK"].sector == "Financial Services"
    assert (
        rows["HDFCBANK"].sector_source == SECTOR_SOURCE and rows["HDFCBANK"].sector_as_of == TODAY
    )
    assert rows["TMPV"].sector is None and rows["TMPV"].sector_source is None
    assert rows["NIFTY"].sector is None  # an index has no sector
    assert "ABB" not in rows  # a constituent that is not an F&O stock is not added
    [listing] = await _runs(db_session_factory, PIPELINE_LIST)
    assert listing.status == "success" and listing.details["stocks"] == 7
    [sector_run] = await _runs(db_session_factory, PIPELINE_SECTORS)
    assert sector_run.details == {"unclassified": ["TMPV"]}


async def test_an_underlying_nse_stops_listing_is_kept_unlisted_and_comes_back(db_session_factory):
    without_infy = "".join(line for line in LOTS.splitlines(keepends=True) if ",INFY " not in line)
    async with db_session_factory() as db:
        await load_lot_file(db, LOTS, today=TODAY, source=LIST_SOURCE)
        _l, dropped = await load_lot_file(
            db, without_infy, today=TODAY + timedelta(days=1), source=LIST_SOURCE
        )
        await db.commit()
    assert dropped.dropped == ["INFY"] and dropped.added == []
    rows = await _rows(db_session_factory)
    assert rows["INFY"].listed is False and rows["INFY"].last_seen == TODAY
    assert rows["RELIANCE"].last_seen == TODAY + timedelta(days=1)

    async with db_session_factory() as db:
        _l, back = await load_lot_file(
            db, LOTS, today=TODAY + timedelta(days=2), source=LIST_SOURCE
        )
        await db.commit()
    assert back.added == ["INFY"]
    assert (await _rows(db_session_factory))["INFY"].first_seen == TODAY


async def test_a_file_that_cannot_be_read_changes_nothing_and_is_recorded_as_failed(
    db_session_factory,
):
    async with db_session_factory() as db:
        await load_lot_file(db, LOTS, today=TODAY, source=LIST_SOURCE)
        await db.commit()
        with pytest.raises(UniverseFormatError):
            await load_lot_file(db, "UNDERLYING,SYMBOL\n", today=TODAY, source=LIST_SOURCE)
        await db.commit()

    assert sum(r.listed for r in (await _rows(db_session_factory)).values()) == 13
    runs = await _runs(db_session_factory, PIPELINE_LIST)
    assert sorted(r.status for r in runs) == ["failed", "success"]


# ---- the refresh, its alerts and its job ----


class FakeSources:
    def __init__(self, lots: str | Exception = LOTS, sectors: str | Exception = SECTORS) -> None:
        self.lots, self.sectors = lots, sectors
        self.calls: list[str] = []

    async def lot_file(self) -> str:
        self.calls.append("lots")
        if isinstance(self.lots, Exception):
            raise self.lots
        return self.lots

    async def sector_file(self) -> str:
        self.calls.append("sectors")
        if isinstance(self.sectors, Exception):
            raise self.sectors
        return self.sectors


def _broker(*names: str):
    async def underlyings() -> set[str]:
        return set(names)

    return underlyings


async def _open_alerts(factory) -> dict[str, EngineAlertEvent]:
    async with factory() as db:
        rows = (
            (
                await db.execute(
                    select(EngineAlertEvent).where(EngineAlertEvent.resolved_at.is_(None))
                )
            )
            .scalars()
            .all()
        )
        return {row.key: row for row in rows if row.key.startswith("universe:fo")}


async def test_a_refresh_loads_both_files_and_a_disagreement_is_an_alert_until_it_clears(
    db_session_factory,
):
    async with db_session_factory() as db:
        outcome = await refresh_universe(
            db,
            sources=FakeSources(),
            cross_check_source=_broker(*INDICES, *STOCKS[1:]),
            today=TODAY,
        )
    assert outcome.listed == 13 and outcome.problems == []
    assert outcome.cross is not None and outcome.cross.missing_there == ["BAJAJ-AUTO"]
    alerts = await _open_alerts(db_session_factory)
    assert set(alerts) == {ALERT_CROSS_CHECK}
    assert "BAJAJ-AUTO" in alerts[ALERT_CROSS_CHECK].detail
    [listing] = await _runs(db_session_factory, PIPELINE_LIST)
    assert listing.details["cross_check"]["missing_there"] == ["BAJAJ-AUTO"]

    async with db_session_factory() as db:
        await refresh_universe(
            db, sources=FakeSources(), cross_check_source=_broker(*INDICES, *STOCKS), today=TODAY
        )
    assert await _open_alerts(db_session_factory) == {}


async def test_a_download_that_fails_keeps_the_list_and_raises_an_alert(db_session_factory):
    async with db_session_factory() as db:
        await refresh_universe(db, sources=FakeSources(), cross_check_source=None, today=TODAY)
        outcome = await refresh_universe(
            db,
            sources=FakeSources(lots=UniverseFetchError("nsearchives answered 403")),
            cross_check_source=None,
            today=TODAY,
        )
    assert outcome.problems == ["nsearchives answered 403"]
    assert sum(r.listed for r in (await _rows(db_session_factory)).values()) == 13
    alerts = await _open_alerts(db_session_factory)
    assert set(alerts) == {ALERT_FETCH} and "403" in alerts[ALERT_FETCH].detail


async def test_sectors_are_downloaded_weekly_not_daily(db_session_factory):
    first, second = FakeSources(), FakeSources()
    moment = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)
    async with db_session_factory() as db:
        await refresh_universe(db, sources=first, cross_check_source=None, today=TODAY, now=moment)
        await refresh_universe(
            db, sources=second, cross_check_source=None, today=TODAY, now=moment + timedelta(days=1)
        )
    assert first.calls == ["lots", "sectors"]
    # a listed stock without a sector (TMPV) makes the next run look again
    assert second.calls == ["lots", "sectors"]

    full = (
        SECTORS + "Tata Motors Passenger Vehicles Ltd.,Automobile and Auto Components,TMPV,EQ,X\n"
    )
    third, fourth = FakeSources(sectors=full), FakeSources(sectors=full)
    async with db_session_factory() as db:
        await refresh_universe(db, sources=third, cross_check_source=None, today=TODAY, now=moment)
        await refresh_universe(
            db, sources=fourth, cross_check_source=None, today=TODAY, now=moment + timedelta(days=1)
        )
    assert third.calls == ["lots", "sectors"] and fourth.calls == ["lots"]


async def test_the_job_downloads_nothing_while_downloading_is_off(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "off")
    sources = FakeSources()
    assert await run_fo_universe_job(db_session_factory, sources=sources) is None
    assert sources.calls == []


async def test_the_job_refreshes_while_it_is_on(db_session_factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    outcome = await run_fo_universe_job(
        db_session_factory, sources=FakeSources(), cross_check_source=_broker(*INDICES, *STOCKS)
    )
    assert outcome is not None and outcome.listed == 13


async def test_the_job_cross_checks_with_kite_while_its_session_is_valid_and_upstox_is_absent(
    db_session_factory, monkeypatch
):
    # Phase g3 (D3): Upstox's public file when Upstox is connected (unchanged); otherwise Kite's
    # NFO dump, named as such, and only while the Kite session is valid.
    from src.orchestration import fo_universe_job as job

    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    monkeypatch.setattr(job, "upstox_cross_check_source", lambda: None)
    monkeypatch.setattr(job, "kite_cross_check_source", lambda: _broker(*INDICES, *STOCKS))
    outcome = await run_fo_universe_job(db_session_factory, sources=FakeSources())
    assert outcome is not None and outcome.cross is not None
    assert outcome.cross.source == job.KITE_CROSS_CHECK_SOURCE and outcome.cross.agrees

    monkeypatch.setattr(job, "kite_cross_check_source", lambda: None)  # no valid Kite session
    outcome = await run_fo_universe_job(db_session_factory, sources=FakeSources())
    assert outcome is not None and outcome.cross is None


def test_the_kite_cross_check_needs_a_valid_kite_session(monkeypatch):
    from src.brokers.base import BrokerCredentials
    from src.orchestration import fo_universe_job as job

    class Store:
        def __init__(self, credentials):
            self.credentials = credentials

        def get_credentials(self, broker):
            return self.credentials if broker == "zerodha" else None

    monkeypatch.setattr(job, "get_secrets_store", lambda: Store(None))
    assert job.kite_cross_check_source() is None
    never = BrokerCredentials(api_key="k")  # a key, never logged in
    monkeypatch.setattr(job, "get_secrets_store", lambda: Store(never))
    assert job.kite_cross_check_source() is None
    valid = BrokerCredentials(api_key="k", access_token="t")
    assert valid.token_status == "valid"
    monkeypatch.setattr(job, "get_secrets_store", lambda: Store(valid))
    assert job.kite_cross_check_source() is not None


# ---- the routes ----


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


@pytest.fixture
def fake_downloads() -> AsyncIterator[FakeSources]:
    sources = FakeSources()

    async def override() -> AsyncIterator[FakeSources]:
        yield sources

    app.dependency_overrides[get_universe_sources] = override
    yield sources
    app.dependency_overrides.pop(get_universe_sources, None)


async def test_before_anything_is_loaded_the_universe_says_so(client, pm, monkeypatch):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "off")
    body = (await client.get("/api/v1/market-data/fo-universe", headers=pm)).json()
    assert body["loaded"] is False and body["underlyings"] == []
    assert "not loaded yet" in body["notice"] and "upload" in body["notice"]
    assert body["fetch"] == "off" and body["cross_check"] is None


async def test_an_administrator_uploads_both_files_and_everyone_reads_the_result(
    client, admin, pm, db_session_factory
):
    early = await client.post(
        "/api/v1/settings/fo-universe/files/sectors", json={"content": SECTORS}, headers=admin
    )
    assert early.status_code == 409 and "fo_mktlots.csv) first" in early.json()["detail"]

    lots = await client.post(
        "/api/v1/settings/fo-universe/files/lots", json={"content": LOTS}, headers=admin
    )
    assert lots.status_code == 200, lots.text
    assert (lots.json()["indices"], lots.json()["stocks"]) == (6, 7)
    sectors = await client.post(
        "/api/v1/settings/fo-universe/files/sectors", json={"content": SECTORS}, headers=admin
    )
    assert sectors.status_code == 200 and sectors.json()["unclassified"] == ["TMPV"]

    body = (await client.get("/api/v1/market-data/fo-universe", headers=pm)).json()
    assert body["loaded"] is True and body["notice"] is None
    assert (body["indices"], body["stocks"], body["unclassified"]) == (6, 7, ["TMPV"])
    assert body["list_source"] == f"uploaded by {ADMIN}"
    hdfc = next(u for u in body["underlyings"] if u["symbol"] == "HDFCBANK")
    assert hdfc["sector"] == "Financial Services" and hdfc["lot_size"] == 650

    async with db_session_factory() as db:
        audits = (
            (
                await db.execute(
                    select(AuditLog).where(AuditLog.action == "fo_universe.file_uploaded")
                )
            )
            .scalars()
            .all()
        )
    assert sorted(a.entity_id for a in audits) == ["lots", "sectors"]


async def test_an_upload_laid_out_differently_is_refused_with_the_reason(client, admin):
    resp = await client.post(
        "/api/v1/settings/fo-universe/files/lots",
        json={"content": "Symbol,Lot\nINFY,400\n"},
        headers=admin,
    )
    assert resp.status_code == 422
    assert "UNDERLYING, SYMBOL" in resp.json()["detail"]
    body = (await client.get("/api/v1/market-data/fo-universe", headers=admin)).json()
    assert body["loaded"] is False


async def test_a_refresh_now_reads_the_sources_and_is_audited(
    client, admin, fake_downloads, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")
    resp = await client.post("/api/v1/settings/fo-universe/refresh", headers=admin)
    assert resp.status_code == 200, resp.text
    assert resp.json()["stocks"] == 7 and resp.json()["problems"] == []
    assert fake_downloads.calls == ["lots", "sectors"]
    body = (await client.get("/api/v1/market-data/fo-universe", headers=admin)).json()
    assert body["list_source"] == LIST_SOURCE and body["sectors_source"] == SECTOR_SOURCE
    async with db_session_factory() as db:
        [audit] = (
            (await db.execute(select(AuditLog).where(AuditLog.action == "fo_universe.refreshed")))
            .scalars()
            .all()
        )
    assert audit.details["listed"] == 13


async def test_what_the_last_change_did_is_kept_and_shown_and_credited_to_the_agent(
    client, admin, fake_downloads, monkeypatch, db_session_factory
):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "on")

    async def refresh() -> dict:
        resp = await client.post("/api/v1/settings/fo-universe/refresh", headers=admin)
        assert resp.status_code == 200, resp.text
        return (await client.get("/api/v1/market-data/fo-universe", headers=admin)).json()

    assert (await refresh())["last_change"] is None  # the first load is not a change
    assert isinstance(fake_downloads.lots, str)
    lines = fake_downloads.lots.splitlines(keepends=True)
    fake_downloads.lots = "".join(
        line.replace("650        ,", "700        ,", 1) if ",HDFCBANK" in line else line
        for line in lines
        if ",UJJIVANSFB" not in line
    )
    changed = (await refresh())["last_change"]
    assert changed["lots"] == [{"symbol": "HDFCBANK", "before": 650, "after": 700}]
    assert (changed["added"], changed["dropped"]) == ([], ["UJJIVANSFB"])
    # A refresh that finds nothing new leaves the last change on the page.
    assert (await refresh())["last_change"] == changed

    async with db_session_factory() as db:
        said = (
            (
                await db.execute(
                    select(OrchestratorDecision.reason).order_by(OrchestratorDecision.at)
                )
            )
            .scalars()
            .all()
        )
    assert "no longer listed: UJJIVANSFB; lot sizes changed: HDFCBANK 650 to 700" in said[1]
    assert "nothing changed" in said[2]


async def test_a_refresh_now_is_refused_while_downloading_is_off(
    client, admin, fake_downloads, monkeypatch
):
    monkeypatch.setattr(get_settings(), "fo_universe_fetch", "off")
    resp = await client.post("/api/v1/settings/fo-universe/refresh", headers=admin)
    assert resp.status_code == 409 and "upload" in resp.json()["detail"]
    assert fake_downloads.calls == []


async def test_only_a_system_administrator_changes_the_universe(client, pm, fake_downloads):
    upload = await client.post(
        "/api/v1/settings/fo-universe/files/lots", json={"content": LOTS}, headers=pm
    )
    refresh = await client.post("/api/v1/settings/fo-universe/refresh", headers=pm)
    assert upload.status_code == 403 and refresh.status_code == 403
    assert fake_downloads.calls == []
