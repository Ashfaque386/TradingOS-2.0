"""Where the calendars are read from: NSE's, RBI's and MOSPI's own sites, and nowhere else.

Only downloads; what is in them is `src.data.official_calendars`' job. Every address is built here
from a fixed host. The two files whose names come from a site's answer (NSE's circular, MOSPI's
release calendar) are taken by name and fetched from that same site, whatever address the answer
gives, and a redirect off these hosts is refused.

NSE is moving from nseindia.com to nseindia.in: on 25 December 2026 www.nseindia.com began sending
every request on to www.nseindia.in, whose certificate is the exchange's own. RBI's website was
replaced on 1 January 2027; the schedule's old page (Scripts/Annualpolicy.aspx) went with it.
"""

import asyncio
import re
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx

from src.data.fundamentals import USER_AGENT
from src.data.official_calendars import RBI_SCHEDULE, not_rbi_page

NSE_HOLIDAY_PAGE = "https://www.nseindia.com/resources/exchange-communication-holidays"
NSE_HOLIDAY_API = "https://www.nseindia.com/api/holiday-master"
NSE_CIRCULARS_PAGE = "https://www.nseindia.com/resources/exchange-communication-circulars"
NSE_CIRCULARS_API = "https://www.nseindia.com/api/circulars"
NSE_CIRCULAR_FILE = "https://nsearchives.nseindia.com/content/circulars/"
RBI_POLICY_PAGE = "https://www.rbi.org.in/functions/monetary-policy/overview"
MOSPI_CALENDAR_API = "https://www.mospi.gov.in/api/documents/get-latest-release-calender"
MOSPI_FILES = "https://www.mospi.gov.in/"
HOSTS = frozenset(
    {
        "www.nseindia.com",
        "nsearchives.nseindia.com",
        "www.nseindia.in",
        "nsearchives.nseindia.in",
        "www.rbi.org.in",
        "rbi.org.in",
        "www.mospi.gov.in",
        "mospi.gov.in",
    }
)
MAX_BYTES = 15 * 1024 * 1024
_CIRCULAR = re.compile(r"^CMTR\d{3,8}\.pdf$")
_MOSPI_FILE = re.compile(r"^uploads/documents/[A-Za-z]+/[^/\\?#]+\.pdf$", re.IGNORECASE)


class CalendarSourceError(Exception):
    """A site did not answer, or not with what was asked for; the message says which and how."""


class CalendarSources:
    """The three sites. One instance per run: the cookies NSE's page sets are kept for its API."""

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        timeout_seconds: float = 40.0,
        tries: int = 3,  # NSE's site turns a request away now and then and takes the next one
        pause_seconds: float = 5.0,
    ) -> None:
        self._tries = tries
        self._pause = pause_seconds
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout_seconds,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._warmed = False

    async def __aenter__(self) -> "CalendarSources":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _get(self, who: str, url: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(1, self._tries):
            try:
                return await self._get_once(who, url, **kwargs)
            except CalendarSourceError:
                await asyncio.sleep(self._pause * attempt)
        return await self._get_once(who, url, **kwargs)

    async def _get_once(self, who: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._client.get(url, **kwargs)
        except httpx.HTTPError as exc:
            raise CalendarSourceError(f"{who} did not answer ({type(exc).__name__})") from None
        if response.url.host not in HOSTS:
            raise CalendarSourceError(f"{who} sent the request on to {response.url.host}")
        if response.status_code != 200:
            raise CalendarSourceError(f"{who} answered {response.status_code}")
        if len(response.content) > MAX_BYTES:
            raise CalendarSourceError(f"{who} sent a file larger than a calendar should be")
        return response

    async def _json(self, who: str, url: str, **kwargs: Any) -> Any:
        response = await self._get(who, url, **kwargs)
        try:
            return response.json()
        except ValueError:
            raise CalendarSourceError(f"{who} answered with something that is not data") from None

    async def _warm(self) -> None:
        if not self._warmed:
            await self._get("NSE", NSE_HOLIDAY_PAGE)
            self._warmed = True

    async def nse_holidays(self) -> Any:
        """The JSON behind NSE's holiday page."""
        await self._warm()
        return await self._json(
            "NSE",
            NSE_HOLIDAY_API,
            params={"type": "trading"},
            headers={"Referer": NSE_HOLIDAY_PAGE},
        )

    async def nse_circulars(self, first: date, last: date) -> Any:
        """The cash market's circulars between two days."""
        await self._warm()
        return await self._json(
            "NSE",
            NSE_CIRCULARS_API,
            params={
                "dept": "CMTR",
                "fromDate": first.strftime("%d-%m-%Y"),
                "toDate": last.strftime("%d-%m-%Y"),
            },
            headers={"Referer": NSE_CIRCULARS_PAGE},
        )

    async def nse_circular(self, name: str) -> bytes:
        """One circular's PDF, by its file name."""
        if not _CIRCULAR.match(name):
            raise CalendarSourceError("NSE names a circular in a way this app does not know")
        return (await self._get("NSE", NSE_CIRCULAR_FILE + name)).content

    async def rbi_policy_page(self) -> str:
        """RBI's Monetary Policy overview, which has the year's meeting schedule on it."""
        response = await self._get("RBI", RBI_POLICY_PAGE)
        problem = not_rbi_page(RBI_POLICY_PAGE, str(response.url), response.text)
        if problem is None and RBI_SCHEDULE not in response.text:
            problem = "RBI's Monetary Policy page has no meeting schedule on it"
        if problem:
            raise CalendarSourceError(problem)
        return response.text

    async def mospi_calendar(self) -> tuple[bytes, str]:
        """MOSPI's newest Advance Release Calendar, and its address."""
        answer = await self._json("MOSPI", MOSPI_CALENDAR_API)
        data = answer.get("data") if isinstance(answer, dict) else None
        name = str(data.get("url", "")) if isinstance(data, dict) else ""
        if not _MOSPI_FILE.match(name) or ".." in name:
            raise CalendarSourceError("MOSPI did not say where its release calendar is")
        url = MOSPI_FILES + quote(name)
        return (await self._get("MOSPI", url)).content, url
