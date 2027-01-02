"""Downloading the calendars (src/data/calendar_sources.py): from three sites and nowhere else."""

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from src.data.calendar_sources import CalendarSourceError, CalendarSources

SAVED = Path(__file__).parent / "fixtures" / "calendars"
MOSPI_NAME = "uploads/documents/releaseCalender/1796812454321-ARC 2026-27 updated.pdf"


def _sources(answer, *, tries: int = 1) -> tuple[CalendarSources, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return answer(request)

    return CalendarSources(httpx.MockTransport(handle), tries=tries, pause_seconds=0), asked


async def test_nses_api_is_asked_after_its_page_so_the_sites_cookies_are_there():
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/holiday-master":
            assert request.headers["cookie"] == "nsit=1"
            return httpx.Response(200, json={"CM": []})
        return httpx.Response(200, headers={"set-cookie": "nsit=1; Path=/"}, text="page")

    sources, asked = _sources(answer)
    async with sources:
        assert await sources.nse_holidays() == {"CM": []}
        await sources.nse_holidays()

    paths = [r.url.path for r in asked]
    assert paths.count("/resources/exchange-communication-holidays") == 1  # once is enough


async def test_the_circulars_are_asked_for_by_day_and_the_file_comes_from_nses_archive():
    sources, asked = _sources(lambda r: httpx.Response(200, json={"data": []}))
    async with sources:
        await sources.nse_circulars(date(2026, 12, 1), date(2026, 12, 25))
        await sources.nse_circular("CMTR78111.pdf")

    query = dict(asked[1].url.params)
    assert query == {"dept": "CMTR", "fromDate": "01-12-2026", "toDate": "25-12-2026"}
    assert str(asked[2].url) == ("https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf")


@pytest.mark.parametrize("name", ["../../etc/passwd", "CMTR1.pdf", "x.pdf", "CMTR78111.pdf?u=1"])
async def test_a_circular_by_any_other_name_is_not_fetched(name):
    sources, asked = _sources(lambda r: httpx.Response(200))
    async with sources:
        with pytest.raises(CalendarSourceError, match="does not know"):
            await sources.nse_circular(name)
    assert asked == []


async def test_mospis_calendar_is_fetched_from_mospi_by_the_name_it_gives():
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/"):
            return httpx.Response(200, json={"data": {"url": MOSPI_NAME}})
        return httpx.Response(200, content=b"%PDF")

    sources, asked = _sources(answer)
    async with sources:
        content, url = await sources.mospi_calendar()

    assert content == b"%PDF" and asked[1].url.host == "www.mospi.gov.in"
    assert url.endswith("1796812454321-ARC%202026-27%20updated.pdf")


@pytest.mark.parametrize(
    "name",
    [
        "https://elsewhere.example/x.pdf",
        "//elsewhere.example/x.pdf",
        "uploads/../x.pdf",
        "x.pdf",
        "",
    ],
)
async def test_an_address_mospi_should_not_give_is_not_followed(name):
    sources, asked = _sources(lambda r: httpx.Response(200, json={"data": {"url": name}}))
    async with sources:
        with pytest.raises(CalendarSourceError, match="did not say where"):
            await sources.mospi_calendar()
    assert len(asked) == 1


async def test_a_redirect_to_another_site_is_refused():
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.rbi.org.in":
            return httpx.Response(302, headers={"location": "https://elsewhere.example/"})
        return httpx.Response(200, text="Meeting Schedule")

    sources, _ = _sources(answer)
    async with sources:
        with pytest.raises(CalendarSourceError, match="sent the request on to elsewhere.example"):
            await sources.rbi_policy_page()


async def test_nse_may_send_a_request_on_to_its_new_address():
    """www.nseindia.com has sent every request on to www.nseindia.in since 25 December 2026."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.nseindia.com":
            moved = request.url.copy_with(host="www.nseindia.in")
            return httpx.Response(301, headers={"location": str(moved)})
        return httpx.Response(200, json={"CM": []})

    sources, asked = _sources(answer)
    async with sources:
        assert await sources.nse_holidays() == {"CM": []}
    assert asked[-1].url.host == "www.nseindia.in"
    assert asked[-1].url.path == "/api/holiday-master"


async def test_a_site_that_turns_one_request_away_is_asked_again():
    page = "Meeting Schedule of the Monetary Policy Committee"
    answers = iter([httpx.Response(403), httpx.Response(200, text=page)])
    sources, asked = _sources(lambda r: next(answers), tries=3)
    async with sources:
        assert await sources.rbi_policy_page() == page
    assert [r.url.path for r in asked] == ["/functions/monetary-policy/overview"] * 2


async def test_rbis_home_page_is_not_its_policy_page():
    """RBI's website sends an address it no longer has on to its home page, which names the
    Monetary Policy in its menu: how the page of the old website went, on 1 January 2027."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text="<a>Monetary Policy Statements</a>")
        return httpx.Response(302, headers={"location": "https://www.rbi.org.in/"})

    sources, asked = _sources(answer, tries=3)
    async with sources:
        with pytest.raises(CalendarSourceError, match="no longer at its address"):
            await sources.rbi_policy_page()
    assert len(asked) == 2  # the old address and the one it names, once


async def test_a_refusal_that_looks_like_an_answer_is_a_refusal_and_is_not_asked_again():
    """RBI's site on 1 and 2 January 2027: 200, and a page that only says "Request Rejected"."""
    refusal = "<html><title>Request Rejected</title>The requested URL was rejected.</html>"
    sources, asked = _sources(lambda r: httpx.Response(200, text=refusal), tries=3)
    async with sources:
        with pytest.raises(CalendarSourceError, match="RBI turned the request away"):
            await sources.rbi_policy_page()
    assert len(asked) == 1


async def test_a_policy_page_without_the_schedule_is_said():
    """Taken for "nothing new", it would go unnoticed until the dates ran out."""
    page = "<title>Monetary Policy Department | Overview</title>"
    sources, asked = _sources(lambda r: httpx.Response(200, text=page), tries=3)
    async with sources:
        with pytest.raises(CalendarSourceError, match="has no meeting schedule on it"):
            await sources.rbi_policy_page()
    assert len(asked) == 1


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (lambda r: httpx.Response(503), "RBI answered 503"),
        (lambda r: httpx.Response(200, content=b"x" * (15 * 1024 * 1024 + 1)), "larger than"),
    ],
)
async def test_what_went_wrong_is_said_in_words(answer, words):
    sources, asked = _sources(answer, tries=2)
    async with sources:
        with pytest.raises(CalendarSourceError, match=words):
            await sources.rbi_policy_page()
    assert len(asked) == 2


async def test_a_site_that_cannot_be_reached_or_does_not_send_data_is_an_error_in_words():
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("no route", request=request)

    sources, _ = _sources(unreachable)
    async with sources:
        with pytest.raises(CalendarSourceError, match=r"NSE did not answer \(ConnectTimeout\)"):
            await sources.nse_holidays()
    sources, _ = _sources(lambda r: httpx.Response(200, text="<html>Access denied</html>"))
    async with sources:
        with pytest.raises(CalendarSourceError, match="something that is not data"):
            await sources.nse_holidays()


def test_the_saved_list_of_circulars_gives_another_address_than_the_one_used():
    """NSE's answer already gives its new address (nseindia.in): only the file name is used."""
    rows = json.loads((SAVED / "nse_circulars_december_2026.json").read_text(encoding="utf-8"))
    [holidays] = [r for r in rows["data"] if "Trading holidays" in r["sub"]]

    assert "nsearchives.nseindia.com" not in holidays["circFilelink"]
