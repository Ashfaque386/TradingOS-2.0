"""The weekly format check (scripts/check_nse_formats.py, gap D4): it downloads NSE's two files and
the three official calendars the way the app does and runs the same parsers; a changed layout fails,
a refused download only warns. Offline: the files are the copies in tests/fixtures, served by a mock
transport, so the row floors of the two trimmed ones are lowered for them."""

import re
from pathlib import Path

import httpx
import pytest

from scripts import check_nse_formats as check
from src.data.calendar_sources import MOSPI_CALENDAR_API, NSE_HOLIDAY_API, RBI_POLICY_PAGE
from src.data.fo_universe import FO_MKTLOTS_URL, TOTAL_MARKET_URL

FIXTURES = Path(__file__).parent / "fixtures" / "fo_universe"
LOTS = (FIXTURES / "fo_mktlots_trimmed.csv").read_text(encoding="utf-8")
SECTORS = (FIXTURES / "nifty_total_market_trimmed.csv").read_text(encoding="utf-8")


def _transport(lots: str | int, sectors: str | int) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = lots if str(request.url) == FO_MKTLOTS_URL else sectors
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _small_floors(monkeypatch):
    monkeypatch.setattr(check, "MIN_STOCKS", 2)
    monkeypatch.setattr(check, "MIN_SECTORS", 2)


async def test_the_current_layouts_read(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    checks = await check.run(_transport(LOTS, SECTORS))
    assert [c.outcome for c in checks] == ["ok", "ok"]
    assert check.report(checks) == 0
    assert "### Live file formats" in (tmp_path / "summary.md").read_text()
    assert "::notice::F&O underlyings" in capsys.readouterr().out


async def test_a_changed_layout_fails(capsys):
    changed = LOTS.replace("SYMBOL", "TICKER", 1)
    checks = await check.run(_transport(changed, SECTORS))
    assert checks[0].outcome == "changed"
    assert check.report(checks) == 1
    assert "::error::F&O underlyings" in capsys.readouterr().out


async def test_too_few_rows_is_a_changed_file(monkeypatch):
    monkeypatch.setattr(check, "MIN_SECTORS", 10_000)
    checks = await check.run(_transport(LOTS, SECTORS))
    assert checks[1].outcome == "changed" and "fewer than" in checks[1].detail


async def test_a_refused_download_only_warns(capsys):
    checks = await check.run(_transport(403, SECTORS))
    assert [c.outcome for c in checks] == ["unreachable", "ok"]
    assert "403" in checks[0].detail
    assert check.report(checks) == 0
    assert "::warning::F&O underlyings" in capsys.readouterr().out


CALENDARS = Path(__file__).parent / "fixtures" / "calendars"
HOLIDAYS = (CALENDARS / "nse_holiday_master_2026.json").read_text(encoding="utf-8")
RBI = (CALENDARS / "rbi_monetary_policy_overview.html").read_text(encoding="utf-8")
RELEASES = (CALENDARS / "mospi_release_calendar_2026_27.txt").read_text(encoding="utf-8")


def _sites(holidays: str = HOLIDAYS, rbi: str | int = RBI) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(NSE_HOLIDAY_API):
            return httpx.Response(200, text=holidays)
        if url == RBI_POLICY_PAGE:
            return httpx.Response(rbi) if isinstance(rbi, int) else httpx.Response(200, text=rbi)
        if url == MOSPI_CALENDAR_API:
            return httpx.Response(200, json={"data": {"url": "uploads/documents/arc/arc.pdf"}})
        return httpx.Response(200, content=b"NSE's page, or the calendar's PDF")

    return httpx.MockTransport(handler)


async def test_the_calendars_are_checked_too(monkeypatch):
    monkeypatch.setattr(check, "pdf_text", lambda _content: RELEASES)
    checks = await check.run_calendars(_sites(), pause_seconds=0)
    assert [c.outcome for c in checks] == ["ok", "ok", "ok"], checks
    assert check.report(checks) == 0


async def test_a_calendar_laid_out_differently_fails_and_a_refusal_only_warns(monkeypatch):
    monkeypatch.setattr(check, "pdf_text", lambda _content: "A calendar of something else")
    changed = HOLIDAYS.replace("tradingDate", "date")
    checks = await check.run_calendars(_sites(changed, rbi=403), pause_seconds=0)
    assert [c.outcome for c in checks] == ["changed", "unreachable", "changed"]
    assert check.report(checks) == 1


async def test_rbi_turning_the_check_away_warns_and_a_schedule_that_reads_as_too_few_fails(
    monkeypatch, capsys
):
    monkeypatch.setattr(check, "pdf_text", lambda _content: RELEASES)
    refused = await check.run_calendars(_sites(rbi="<title>Request Rejected</title>"))
    assert [c.outcome for c in refused] == ["ok", "unreachable", "ok"]
    assert check.report(refused) == 0
    assert "::warning::RBI's meeting schedule: RBI turned the" in capsys.readouterr().out

    none_yet = await check.run_calendars(_sites(rbi="<title>Monetary Policy</title>"))
    assert [c.outcome for c in none_yet] == ["ok", "unreachable", "ok"]
    assert none_yet[1].detail == "RBI's Monetary Policy page has no meeting schedule on it"

    other = await check.run_calendars(_sites(rbi=RBI.replace("<tr>", "<p>")))
    only_february = re.sub(r"<tr> <td>\w+ \d, .*, 2026</td></tr>", "", RBI)
    few = await check.run_calendars(_sites(rbi=only_february))
    assert (other[1].outcome, few[1].outcome) == ("changed", "changed")
    assert "no meeting that can be read" in other[1].detail
    assert "fewer than the 4" in few[1].detail


def test_the_live_addresses_are_the_ones_the_app_uses():
    assert FO_MKTLOTS_URL.startswith("https://nsearchives.nseindia.com/")
    assert TOTAL_MARKET_URL.startswith("https://www.niftyindices.com/")
