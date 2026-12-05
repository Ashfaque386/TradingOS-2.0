"""A company's quarterly results, read from its integrated filing on NSE (gap G28).

Since 2025 listed companies file their quarterly results with NSE as an "integrated filing";
each carries an XBRL instance document with the results in machine-readable form. NSE's older
results endpoints still answer, but stop at the quarter to December 2024, so they are not used.

What is read, for the quarter alone (the filing also carries the year to date):

- revenue: "Revenue from operations", or a bank's "Income" (its results format has no
  revenue-from-operations line), named by `revenue_basis`;
- net profit: the profit for the period;
- basic EPS.

Consolidated figures are preferred; a company that files only standalone results gets those. A
figure the filing does not carry is left out, never estimated. BSE was the planned fallback, but
it refuses requests from this app (403 on every endpoint, 2026-12-05), so there is none: a
company NSE will not serve has no fundamentals, and says so.

The XBRL is read with patterns, not an XML parser: the instance documents are flat (contexts, then
facts), and a document that declares a DTD or entities is refused outright, so nothing in a filing
can make the reader fetch or expand anything.

Valuation is computed on read from these rows and the lake's closes (`valuation_for`): trailing
EPS over the last four reported quarters, and the P/E and earnings yield it gives. Neither is
stored, and either is null when an input is missing or the trailing EPS is not positive.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.data.lake import read_daily_bars
from src.models.company_fundamentals import CompanyFundamentals
from src.models.market_data_provenance import MarketDataProvenance

logger = structlog.get_logger(__name__)

# Not imported from the engine: the heartbeat reaches this module through the agents' skills and
# must load nothing under src.engine (tests/test_agents_heartbeat.py).
IST = ZoneInfo("Asia/Kolkata")
SOURCE = "nse_integrated_filing"
NSE_HOME = "https://www.nseindia.com/companies-listing/corporate-integrated-filing"
NSE_FILINGS_URL = "https://www.nseindia.com/api/integrated-filing-results"
# NSE answers a browser, not a script that says it is one; its API also wants the cookies the
# listing page sets first.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
FINANCIALS_TYPE = "Integrated Filing- Financials"
FILING_HOSTS = ("nsearchives.nseindia.in", "archives.nseindia.com", "www.nseindia.com")
MAX_XBRL_BYTES = 5 * 1024 * 1024

REVENUE_TAGS: tuple[tuple[str, Literal["revenue_from_operations", "total_income"]], ...] = (
    ("RevenueFromOperations", "revenue_from_operations"),
    ("Income", "total_income"),  # a bank's results format
)
PROFIT_TAGS = ("ProfitLossForPeriod", "ProfitLossForThePeriod")
EPS_TAGS = (
    "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
    "BasicEarningsPerShareAfterExtraordinaryItems",
    "BasicEarningsLossPerShareFromContinuingOperations",
)

_CONTEXT = re.compile(r"<xbrli:context\b[^>]*\bid=\"([^\"]+)\"[^>]*>(.*?)</xbrli:context>", re.S)
_START = re.compile(r"<xbrli:startDate>\s*([0-9-]+)\s*</xbrli:startDate>")
_END = re.compile(r"<xbrli:endDate>\s*([0-9-]+)\s*</xbrli:endDate>")
_FACT = re.compile(
    r"<in-capmkt:(\w+)\b([^>]*?)>\s*([^<]*?)\s*</in-capmkt:\1>",
    re.S,
)
_CONTEXT_REF = re.compile(r"\bcontextRef=\"([^\"]+)\"")


class FundamentalsError(Exception):
    """A filing could not be read, or NSE would not answer."""


@dataclass(frozen=True, slots=True)
class QuarterResult:
    symbol: str | None
    period_start: date
    period_end: date
    consolidated: bool | None
    revenue: Decimal | None
    revenue_basis: Literal["revenue_from_operations", "total_income"]
    net_profit: Decimal | None
    eps_basic: Decimal | None
    share_count: Decimal | None
    audited: bool | None


def _number(text: str) -> Decimal | None:
    try:
        return Decimal(text.replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def parse_results_xbrl(document: bytes | str) -> QuarterResult:
    """The quarter's figures from an integrated filing's XBRL instance document.

    The quarter is the plain (dimensionless) duration context ending last, of three months or
    so; the year-to-date context beside it is longer and is not read. Raises `FundamentalsError`
    for a document that is not one, or that declares a DTD or entities."""
    text = document.decode("utf-8", errors="replace") if isinstance(document, bytes) else document
    head = text[:4096].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in text.upper():
        raise FundamentalsError("the filing declares a DTD or entities; it is not read")

    periods: dict[str, tuple[date, date]] = {}
    for context_id, body in _CONTEXT.findall(text):
        if "<xbrli:segment" in body or "<xbrli:scenario" in body:
            continue  # a dimension: a segment, an expense line, a director
        starts, ends = _START.search(body), _END.search(body)
        if starts and ends:
            periods[context_id] = (
                date.fromisoformat(starts.group(1)),
                date.fromisoformat(ends.group(1)),
            )
    quarters = {cid: span for cid, span in periods.items() if 80 <= (span[1] - span[0]).days <= 100}
    if not quarters:
        raise FundamentalsError("the filing has no quarter-long reporting period")
    quarter_id, (start, end) = max(quarters.items(), key=lambda item: item[1][1])

    facts: dict[str, str] = {}
    for tag, attrs, value in _FACT.findall(text):
        ref = _CONTEXT_REF.search(attrs)
        if ref and ref.group(1) == quarter_id and tag not in facts:
            facts[tag] = value

    revenue: Decimal | None = None
    basis: Literal["revenue_from_operations", "total_income"] = "revenue_from_operations"
    for tag, tag_basis in REVENUE_TAGS:
        if tag in facts and (revenue := _number(facts[tag])) is not None:
            basis = tag_basis
            break
    profit = next(
        (n for t in PROFIT_TAGS if t in facts and (n := _number(facts[t])) is not None), None
    )
    eps = next((n for t in EPS_TAGS if t in facts and (n := _number(facts[t])) is not None), None)
    nature = facts.get("NatureOfReportStandaloneConsolidated", "").strip().lower()
    audited = facts.get("WhetherResultsAreAuditedOrUnaudited", "").strip().lower()
    paid_up = _number(facts.get("PaidUpValueOfEquityShareCapital", ""))
    face = _number(facts.get("FaceValueOfEquityShareCapital", ""))
    shares = (paid_up / face).to_integral_value() if paid_up and face and face > 0 else None
    return QuarterResult(
        symbol=facts.get("Symbol") or None,
        period_start=start,
        period_end=end,
        consolidated={"consolidated": True, "standalone": False}.get(nature),
        revenue=revenue,
        revenue_basis=basis,
        net_profit=profit,
        eps_basic=eps,
        share_count=shares,
        audited={"audited": True, "unaudited": False}.get(audited),
    )


@dataclass(frozen=True, slots=True)
class Filing:
    """One Financials row of NSE's integrated-filing list."""

    symbol: str
    quarter_end: date
    consolidated: bool
    audited: bool | None
    filed_at: datetime | None
    xbrl_url: str


def _nse_date(text: str | None) -> date | None:
    for fmt in ("%d-%b-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime((text or "").strip().title(), fmt).date()
        except ValueError:
            continue
    return None


def _nse_stamp(text: str | None) -> datetime | None:
    try:
        moment = datetime.strptime((text or "").strip().title(), "%d-%b-%Y %H:%M:%S")
    except ValueError:
        return None
    return moment.replace(tzinfo=IST).astimezone(UTC)


def financials_filings(symbol: str, rows: Iterable[dict[str, Any]]) -> list[Filing]:
    """The Financials filings in NSE's list, one per quarter: consolidated where the company files
    both, newest first. A row without an XBRL link on NSE's archive is skipped."""
    by_quarter: dict[date, Filing] = {}
    for row in rows:
        if row.get("type") != FINANCIALS_TYPE:
            continue
        quarter_end = _nse_date(row.get("qe_Date"))
        url = str(row.get("xbrl") or "")
        host = re.match(r"https://([^/]+)/", url)
        if quarter_end is None or host is None or host.group(1) not in FILING_HOSTS:
            continue
        consolidated = str(row.get("consolidated") or "").lower() == "consolidated"
        audited_text = str(row.get("audited") or "").lower().replace("-", "")
        filing = Filing(
            symbol=symbol,
            quarter_end=quarter_end,
            consolidated=consolidated,
            audited={"audited": True, "unaudited": False}.get(audited_text),
            filed_at=_nse_stamp(row.get("broadcast_Date") or row.get("creation_Date")),
            xbrl_url=url,
        )
        held = by_quarter.get(quarter_end)
        if held is None or (consolidated and not held.consolidated):
            by_quarter[quarter_end] = filing
    return sorted(by_quarter.values(), key=lambda f: f.quarter_end, reverse=True)


class NseFilings:
    """NSE's integrated-filing list and the XBRL files it links. One instance per run: the cookies
    the listing page sets are kept for the API calls after it."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=30.0,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._warmed = False

    async def __aenter__(self) -> "NseFilings":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _warm(self) -> None:
        if not self._warmed:
            await self._client.get(NSE_HOME)
            self._warmed = True

    async def filings(self, symbol: str) -> list[Filing]:
        await self._warm()
        response = await self._client.get(
            NSE_FILINGS_URL,
            params={"index": "equities", "symbol": symbol},
            headers={"Referer": NSE_HOME},
        )
        if response.status_code != 200:
            raise FundamentalsError(f"NSE answered {response.status_code} for {symbol}'s filings")
        try:
            rows = response.json().get("data") or []
        except ValueError as exc:
            raise FundamentalsError(f"NSE's answer for {symbol} was not JSON") from exc
        return financials_filings(symbol, rows)

    async def xbrl(self, url: str) -> bytes:
        response = await self._client.get(url, headers={"Referer": NSE_HOME})
        if response.status_code != 200:
            raise FundamentalsError(f"NSE answered {response.status_code} for {url}")
        if len(response.content) > MAX_XBRL_BYTES:
            raise FundamentalsError(f"{url} is larger than a results filing should be")
        return response.content


@dataclass(frozen=True, slots=True)
class RefreshResult:
    symbols: int
    stored: int
    failed: dict[str, str]


async def refresh_fundamentals(
    db: AsyncSession,
    symbols: Iterable[str],
    *,
    source: NseFilings,
    quarters: int = 8,
) -> RefreshResult:
    """Fetches each symbol's newest quarters that are not stored yet and stores them, and records
    the run in `market_data_provenance` (pipeline 'fundamentals'). One symbol NSE will not serve
    is noted and skipped; it does not stop the others."""
    started = datetime.now(UTC)
    symbols = sorted(set(symbols))
    stored = 0
    failed: dict[str, str] = {}
    for symbol in symbols:
        try:
            held = set(
                (
                    await db.execute(
                        select(
                            CompanyFundamentals.period_end, CompanyFundamentals.consolidated
                        ).where(CompanyFundamentals.symbol == symbol)
                    )
                ).all()
            )
            for filing in (await source.filings(symbol))[:quarters]:
                if (filing.quarter_end, filing.consolidated) in held:
                    continue
                result = parse_results_xbrl(await source.xbrl(filing.xbrl_url))
                if result.period_end != filing.quarter_end:
                    raise FundamentalsError(
                        f"{filing.xbrl_url} reports the quarter to {result.period_end}, "
                        f"not {filing.quarter_end}"
                    )
                db.add(
                    CompanyFundamentals(
                        symbol=symbol,
                        period_start=result.period_start,
                        period_end=result.period_end,
                        consolidated=filing.consolidated,
                        revenue=result.revenue,
                        revenue_basis=result.revenue_basis,
                        net_profit=result.net_profit,
                        eps_basic=result.eps_basic,
                        share_count=result.share_count,
                        audited=result.audited if result.audited is not None else filing.audited,
                        filed_at=filing.filed_at,
                        source=SOURCE,
                        filing_url=filing.xbrl_url,
                    )
                )
                await db.flush()
                stored += 1
        except (FundamentalsError, httpx.HTTPError) as exc:
            failed[symbol] = str(exc)[:300] or type(exc).__name__
            logger.warning("fundamentals.symbol_failed", symbol=symbol, error=failed[symbol])
    status = "success" if not failed else ("failed" if len(failed) == len(symbols) else "partial")
    db.add(
        MarketDataProvenance(
            pipeline="fundamentals",
            source=SOURCE,
            status=status,
            symbols_processed=len(symbols) - len(failed),
            rows_ingested=stored,
            error_message=("; ".join(f"{s}: {e}" for s, e in failed.items()))[:1024] or None,
            details={"failed": sorted(failed)} if failed else None,
            started_at=started,
        )
    )
    await db.commit()
    return RefreshResult(symbols=len(symbols), stored=stored, failed=failed)


async def last_success(db: AsyncSession, pipeline: str) -> datetime | None:
    return (
        await db.execute(
            select(MarketDataProvenance.completed_at)
            .where(
                MarketDataProvenance.pipeline == pipeline,
                MarketDataProvenance.status.in_(("success", "partial")),
            )
            .order_by(MarketDataProvenance.completed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def quarters_for(db: AsyncSession, symbol: str) -> list[CompanyFundamentals]:
    """A symbol's stored quarters, newest first: consolidated where both are held."""
    rows = (
        (
            await db.execute(
                select(CompanyFundamentals)
                .where(CompanyFundamentals.symbol == symbol)
                .order_by(CompanyFundamentals.period_end.desc())
            )
        )
        .scalars()
        .all()
    )
    chosen: dict[date, CompanyFundamentals] = {}
    for row in rows:
        held = chosen.get(row.period_end)
        if held is None or (row.consolidated and not held.consolidated):
            chosen[row.period_end] = row
    return sorted(chosen.values(), key=lambda r: r.period_end, reverse=True)


@dataclass(frozen=True, slots=True)
class Valuation:
    symbol: str
    close: Decimal | None
    close_date: date | None
    trailing_eps: Decimal | None
    eps_quarters: list[date]
    pe: Decimal | None
    earnings_yield_pct: Decimal | None
    # Why a figure is missing, in words; None when all are there.
    gap: str | None
    # How the trailing EPS was worked out when it is not a plain sum (a split or bonus restated).
    note: str | None = None


# A share count that moves by more than this within the four quarters is a split or a bonus, not
# the ordinary trickle of employee share options.
SHARE_COUNT_JUMP = Decimal("0.05")


@dataclass(frozen=True, slots=True)
class TrailingEps:
    eps: Decimal | None
    quarters: list[date]
    gap: str | None
    note: str | None = None


def trailing_eps(quarters: list[CompanyFundamentals]) -> TrailingEps:
    """The sum of the last four quarters' basic EPS, all on one basis (consolidated or standalone)
    and consecutive. Otherwise None and why.

    Each quarter's EPS is per the shares of its own day. When the share count moves by more than
    `SHARE_COUNT_JUMP` across the four (a split or bonus: HDFC Bank's 1:1 bonus of August 2025
    halved its EPS from then on), each EPS is restated to the newest share count first, and the
    note says so; without the share counts to do that, there is no trailing EPS."""
    if len(quarters) < 4:
        return TrailingEps(
            None, [], f"only {len(quarters)} quarter(s) of results are held; four are needed"
        )
    last = quarters[:4]
    if len({q.consolidated for q in last}) > 1:
        return TrailingEps(
            None, [], "the last four quarters mix consolidated and standalone results"
        )
    for newer, older in zip(last, last[1:], strict=False):
        if not timedelta(days=80) <= newer.period_end - older.period_end <= timedelta(days=100):
            return TrailingEps(None, [], "the last four quarters held are not consecutive")
    if any(q.eps_basic is None for q in last):
        return TrailingEps(None, [], "a filing among the last four quarters carries no EPS")
    counts = [q.share_count for q in last]
    known = [c for c in counts if c]
    jumped = bool(known) and (max(known) - min(known)) / max(known) > SHARE_COUNT_JUMP
    period_ends = [q.period_end for q in last]
    if not jumped:
        return TrailingEps(
            sum((q.eps_basic or Decimal(0) for q in last), Decimal(0)), period_ends, None
        )
    if any(not c for c in counts):
        return TrailingEps(
            None,
            [],
            "the share count changed (a split or bonus) and a filing does not give it, so the "
            "quarters cannot be put on one footing",
        )
    shares = [c for c in counts if c]  # all four, as just checked
    newest = shares[0]
    # Only a quarter on the other side of the jump is restated; one whose count merely drifted
    # (options exercised) keeps its EPS as filed.
    factors = [
        n / newest if abs(n - newest) / newest > SHARE_COUNT_JUMP else Decimal(1) for n in shares
    ]
    restated = sum(
        ((q.eps_basic or Decimal(0)) * f for q, f in zip(last, factors, strict=True)),
        Decimal(0),
    ).quantize(Decimal("0.0001"))
    changed = [q.period_end.isoformat() for q, f in zip(last, factors, strict=True) if f != 1]
    return TrailingEps(
        restated,
        period_ends,
        None,
        "the share count changed within these quarters (a split or bonus), so the EPS of "
        f"{', '.join(changed)} is restated to the newest share count",
    )


def latest_close(lake_root: Path, symbol: str, today: date) -> tuple[Decimal | None, date | None]:
    bars = read_daily_bars(lake_root, symbol, today - timedelta(days=14), today, real_only=True)
    if bars.empty:
        return None, None
    row = bars.iloc[-1]
    return Decimal(str(round(float(row["close"]), 4))), bars.index[-1].date()


async def valuation_for(
    db: AsyncSession, symbol: str, *, lake_root: Path, today: date | None = None
) -> Valuation:
    day = today or datetime.now(IST).date()
    trailing = trailing_eps(await quarters_for(db, symbol))
    eps, eps_quarters, gap = trailing.eps, trailing.quarters, trailing.gap
    close, close_date = latest_close(lake_root, symbol, day)
    if close is None:
        gap = gap or "the data lake has no real close in the last two weeks"
    pe = earnings_yield = None
    if eps is not None and close is not None:
        if eps > 0:
            pe = (close / eps).quantize(Decimal("0.01"))
            earnings_yield = (eps / close * 100).quantize(Decimal("0.01"))
        else:
            gap = "the trailing EPS is not positive, so a P/E would mean nothing"
    return Valuation(
        symbol=symbol,
        close=close,
        close_date=close_date,
        trailing_eps=eps,
        eps_quarters=eps_quarters,
        pe=pe,
        earnings_yield_pct=earnings_yield,
        gap=gap,
        note=trailing.note,
    )
