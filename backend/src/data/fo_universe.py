"""The F&O universe: every underlying with futures and options on NSE, its lot size and its sector.

The Screener ranks this universe (docs/orderblock-analysis.md, sections 4.3 and 6, phase (b)).
Nothing here is invented: each fact has a published source, kept on the row and in the run's
`market_data_provenance` record.

- **The list and lot sizes**: NSE's own `fo_mktlots.csv` (`FO_MKTLOTS_URL`). Its first rows are the
  index underlyings, then a row reading "Derivatives on Individual Securities", then one row per
  stock; each row gives the lot size for each contract month NSE lists.
- **The sector of a stock**: the `Industry` column of NSE Indices' Nifty Total Market constituents
  file (`TOTAL_MARKET_URL`). A stock that file does not list is left unclassified, never guessed.
- **A cross-check**: the futures in Upstox's public instrument master, by underlying. A
  disagreement is an engine alert for a person to look at, not a silent pick of either side.

A file whose layout is not the one described here is refused with the reason
(`UniverseFormatError`): a renamed column or a missing section must not quietly empty the universe.
An administrator can upload either file in Settings when the download is off or fails.
"""

import csv
import io
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.fo_underlying import FoUnderlying
from src.models.market_data_provenance import MarketDataProvenance
from src.orchestration.engine_alerts import AlertCandidate, sync_conditions_safely

logger = structlog.get_logger(__name__)

FO_MKTLOTS_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
TOTAL_MARKET_URL = "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv"
LIST_SOURCE = "NSE fo_mktlots.csv"
SECTOR_SOURCE = "NSE Indices Nifty Total Market (Industry)"
CROSS_CHECK_SOURCE = "Upstox instrument master"
USER_AGENT = "TradingOS F&O universe sync"
MAX_FILE_BYTES = 2 * 1024 * 1024
SECTORS_DUE_AFTER = timedelta(days=6, hours=20)

PIPELINE_LIST = "fo_universe"
PIPELINE_SECTORS = "fo_sectors"
ALERT_FETCH = "universe:fo:fetch"
ALERT_CROSS_CHECK = "universe:fo:cross_check"

STOCK_SECTION = "derivatives on individual securities"
_MONTH = re.compile(r"^[A-Z]{3}-\d{2}$")
_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,31}$")

Kind = Literal["index", "stock"]


class UniverseFormatError(ValueError):
    """A file is not laid out the way this module reads it; the message says how."""


class UniverseFetchError(Exception):
    """A file could not be downloaded."""


@dataclass(frozen=True, slots=True)
class ListedUnderlying:
    symbol: str
    kind: Kind
    name: str
    lot_size: int | None
    lot_month: str | None


def _rows(text: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    return [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]


def parse_fo_mktlots(text: str) -> list[ListedUnderlying]:
    """NSE's `fo_mktlots.csv` -> its underlyings in file order, indices first."""
    rows = _rows(text)
    if not rows:
        raise UniverseFormatError("the F&O lot-size file is empty")
    header = rows[0]
    if [cell.upper() for cell in header[:2]] != ["UNDERLYING", "SYMBOL"]:
        raise UniverseFormatError(
            f"the F&O lot-size file should start with the columns UNDERLYING, SYMBOL; it starts "
            f"with {', '.join(header[:2]) or 'nothing'}"
        )
    months = [cell.upper() for cell in header[2:]]
    while months and not months[-1]:
        months.pop()
    if not months or not all(_MONTH.match(month) for month in months):
        raise UniverseFormatError(
            "the F&O lot-size file's month columns are not all of the form DEC-26: "
            + ", ".join(months[:6])
        )

    listed: list[ListedUnderlying] = []
    seen: set[str] = set()
    kind: Kind = "index"
    for row in rows[1:]:
        if row[0].lower() == STOCK_SECTION:
            if kind == "stock":
                raise UniverseFormatError("the F&O lot-size file has two stock sections")
            kind = "stock"
            continue
        if len(row) > 1 and row[1].upper() == "SYMBOL":
            raise UniverseFormatError(
                f"the F&O lot-size file has a section {row[0]!r} where 'Derivatives on Individual "
                "Securities' was expected: its layout has changed"
            )
        symbol = row[1].upper() if len(row) > 1 else ""
        if not _SYMBOL.match(symbol):
            raise UniverseFormatError(
                f"a row of the F&O lot-size file has no usable symbol: {row[:2]}"
            )
        if symbol in seen:
            raise UniverseFormatError(f"{symbol} is listed twice in the F&O lot-size file")
        seen.add(symbol)
        lot_size: int | None = None
        lot_month: str | None = None
        for month, cell in zip(months, row[2:], strict=False):
            if not cell:
                continue
            if not cell.isdigit() or int(cell) <= 0:
                raise UniverseFormatError(
                    f"{symbol}'s lot size for {month} is not a whole number: {cell!r}"
                )
            lot_size, lot_month = int(cell), month
            break
        listed.append(ListedUnderlying(symbol, kind, row[0][:120], lot_size, lot_month))

    if kind != "stock":
        raise UniverseFormatError(
            "the F&O lot-size file has no 'Derivatives on Individual Securities' section: its "
            "layout has changed"
        )
    if not any(u.kind == "index" for u in listed) or not any(u.kind == "stock" for u in listed):
        raise UniverseFormatError("the F&O lot-size file lists no indices or no stocks")
    return listed


def parse_sector_file(text: str) -> dict[str, str]:
    """NSE Indices' constituents CSV -> {symbol: industry}."""
    rows = _rows(text)
    if not rows:
        raise UniverseFormatError("the sector file is empty")
    header = rows[0]
    try:
        symbol_at, industry_at = header.index("Symbol"), header.index("Industry")
    except ValueError:
        raise UniverseFormatError(
            "the sector file should have the columns Symbol and Industry; it has "
            + ", ".join(header[:6])
        ) from None
    sectors: dict[str, str] = {}
    for row in rows[1:]:
        if len(row) <= max(symbol_at, industry_at):
            continue
        symbol, industry = row[symbol_at].upper(), " ".join(row[industry_at].split())
        if symbol and industry:
            sectors[symbol] = industry[:64]
    if not sectors:
        raise UniverseFormatError("the sector file lists no symbol with an industry")
    return sectors


@dataclass(frozen=True, slots=True)
class CrossCheck:
    source: str
    # Underlyings NSE lists that the other source has no futures for, and the other way round.
    missing_there: list[str]
    only_there: list[str]

    @property
    def agrees(self) -> bool:
        return not self.missing_there and not self.only_there

    def as_details(self) -> dict[str, object]:
        return {
            "source": self.source,
            "agrees": self.agrees,
            "missing_there": self.missing_there,
            "only_there": self.only_there,
        }


def cross_check(
    listed: Iterable[ListedUnderlying], other: Iterable[str], *, source: str
) -> CrossCheck:
    ours = {u.symbol for u in listed}
    theirs = {name.strip().upper() for name in other if name.strip()}
    return CrossCheck(source, sorted(ours - theirs), sorted(theirs - ours))


# ---- applying a file to the table ----


@dataclass(frozen=True, slots=True)
class LotChange:
    symbol: str
    before: int
    after: int


@dataclass(frozen=True, slots=True)
class ListingChange:
    indices: int
    stocks: int
    added: list[str]
    dropped: list[str]
    lots: list[LotChange] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class SectorChange:
    classified: int
    unclassified: list[str]


async def apply_listing(
    db: AsyncSession, listed: Sequence[ListedUnderlying], *, today: date, source: str
) -> ListingChange:
    """Makes the table match the list. An underlying no longer listed is kept, marked unlisted."""
    rows = {row.symbol: row for row in (await db.execute(select(FoUnderlying))).scalars().all()}
    added: list[str] = []
    lots: list[LotChange] = []
    wanted = {u.symbol for u in listed}
    for underlying in listed:
        row = rows.get(underlying.symbol)
        if row is None:
            row = FoUnderlying(symbol=underlying.symbol, first_seen=today)
            db.add(row)
            added.append(underlying.symbol)
        elif not row.listed:
            added.append(underlying.symbol)
        elif row.lot_size and underlying.lot_size and row.lot_size != underlying.lot_size:
            lots.append(LotChange(underlying.symbol, row.lot_size, underlying.lot_size))
        row.kind = underlying.kind
        row.name = underlying.name
        row.lot_size = underlying.lot_size
        row.lot_month = underlying.lot_month
        row.listed = True
        row.list_source = source
        row.last_seen = today
        if underlying.kind == "index":
            row.sector, row.sector_source, row.sector_as_of = None, None, None
    dropped = sorted(s for s, row in rows.items() if row.listed and s not in wanted)
    for symbol in dropped:
        rows[symbol].listed = False
    await db.flush()
    return ListingChange(
        indices=sum(1 for u in listed if u.kind == "index"),
        stocks=sum(1 for u in listed if u.kind == "stock"),
        added=sorted(added),
        dropped=dropped,
        lots=sorted(lots, key=lambda c: c.symbol),
    )


async def apply_sectors(
    db: AsyncSession, sectors: dict[str, str], *, today: date, source: str
) -> SectorChange:
    """Gives each listed stock the sector the file has for it, or none: unclassified."""
    stocks = (
        (
            await db.execute(
                select(FoUnderlying).where(FoUnderlying.kind == "stock", FoUnderlying.listed)
            )
        )
        .scalars()
        .all()
    )
    unclassified: list[str] = []
    for row in stocks:
        sector = sectors.get(row.symbol)
        if sector is None:
            row.sector, row.sector_source, row.sector_as_of = None, None, None
            unclassified.append(row.symbol)
        else:
            row.sector, row.sector_source, row.sector_as_of = sector, source, today
    await db.flush()
    return SectorChange(
        classified=len(stocks) - len(unclassified), unclassified=sorted(unclassified)
    )


async def unclassified_stocks(db: AsyncSession) -> list[str]:
    return sorted(
        (
            await db.execute(
                select(FoUnderlying.symbol).where(
                    FoUnderlying.kind == "stock", FoUnderlying.listed, FoUnderlying.sector.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )


def _provenance(
    pipeline: str,
    source: str,
    status: Literal["success", "failed"],
    started: datetime,
    *,
    rows: int = 0,
    error: str | None = None,
    details: dict[str, object] | None = None,
) -> MarketDataProvenance:
    return MarketDataProvenance(
        pipeline=pipeline,
        source=source[:64],
        status=status,
        symbols_processed=rows,
        rows_ingested=rows,
        error_message=error[:1024] if error else None,
        details=details,
        started_at=started,
    )


async def load_lot_file(
    db: AsyncSession, text: str, *, today: date, source: str
) -> tuple[list[ListedUnderlying], ListingChange]:
    """Parses and applies a lot-size file, and records it. Raises `UniverseFormatError` (recorded
    as a failed run) when the file cannot be read. The caller commits."""
    started = datetime.now(UTC)
    try:
        listed = parse_fo_mktlots(text)
    except UniverseFormatError as exc:
        db.add(_provenance(PIPELINE_LIST, source, "failed", started, error=str(exc)))
        raise
    change = await apply_listing(db, listed, today=today, source=source)
    db.add(
        _provenance(
            PIPELINE_LIST,
            source,
            "success",
            started,
            rows=len(listed),
            details={
                "indices": change.indices,
                "stocks": change.stocks,
                "added": change.added,
                "dropped": change.dropped,
                "lots": [asdict(lot) for lot in change.lots],
            },
        )
    )
    return listed, change


async def load_sector_file(
    db: AsyncSession, text: str, *, today: date, source: str
) -> SectorChange:
    """Parses and applies a sector file, and records it. Raises `UniverseFormatError` (recorded as a
    failed run) when the file cannot be read. The caller commits."""
    started = datetime.now(UTC)
    try:
        sectors = parse_sector_file(text)
    except UniverseFormatError as exc:
        db.add(_provenance(PIPELINE_SECTORS, source, "failed", started, error=str(exc)))
        raise
    change = await apply_sectors(db, sectors, today=today, source=source)
    db.add(
        _provenance(
            PIPELINE_SECTORS,
            source,
            "success",
            started,
            rows=change.classified,
            details={"unclassified": change.unclassified},
        )
    )
    return change


# ---- downloading ----


class UniverseSources(Protocol):
    async def lot_file(self) -> str: ...

    async def sector_file(self) -> str: ...


class NseUniverseSources:
    """Downloads the two files. One instance per run."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=30.0,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "text/csv, text/plain;q=0.9, */*;q=0.5"},
        )

    async def __aenter__(self) -> "NseUniverseSources":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _text(self, url: str) -> str:
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as exc:
            raise UniverseFetchError(f"{url} could not be reached: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise UniverseFetchError(f"{url} answered {response.status_code}")
        if len(response.content) > MAX_FILE_BYTES:
            raise UniverseFetchError(f"{url} sent more than {MAX_FILE_BYTES} bytes")
        return response.text

    async def lot_file(self) -> str:
        return await self._text(FO_MKTLOTS_URL)

    async def sector_file(self) -> str:
        return await self._text(TOTAL_MARKET_URL)


# The underlyings another source lists futures for, or an exception saying why it cannot say.
CrossCheckSource = Callable[[], Awaitable[set[str]]]


@dataclass
class RefreshOutcome:
    listed: int = 0
    change: ListingChange | None = None
    sectors: SectorChange | None = None
    cross: CrossCheck | None = None
    problems: list[str] = field(default_factory=list)


async def _last_success(db: AsyncSession, pipeline: str) -> datetime | None:
    return (
        await db.execute(
            select(MarketDataProvenance.completed_at)
            .where(
                MarketDataProvenance.pipeline == pipeline, MarketDataProvenance.status == "success"
            )
            .order_by(MarketDataProvenance.completed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def refresh_universe(
    db: AsyncSession,
    *,
    sources: UniverseSources,
    cross_check_source: CrossCheckSource | None,
    cross_check_name: str = CROSS_CHECK_SOURCE,
    today: date,
    now: datetime | None = None,
) -> RefreshOutcome:
    """Downloads NSE's list and applies it; the sector file too when a week old or a listed stock
    has none; cross-checks the list when a source for that is given. Each step is recorded in
    `market_data_provenance`; a failure, or a disagreement, is an engine alert. Commits."""
    moment = now or datetime.now(UTC)
    outcome = RefreshOutcome()
    listed: list[ListedUnderlying] | None = None
    try:
        text = await sources.lot_file()
        listed, outcome.change = await load_lot_file(db, text, today=today, source=LIST_SOURCE)
        outcome.listed = len(listed)
    except UniverseFetchError as exc:
        db.add(_provenance(PIPELINE_LIST, LIST_SOURCE, "failed", moment, error=str(exc)))
        outcome.problems.append(str(exc))
    except UniverseFormatError as exc:
        outcome.problems.append(str(exc))
    await db.commit()

    if listed is not None:
        last = await _last_success(db, PIPELINE_SECTORS)
        if last is None or moment - last >= SECTORS_DUE_AFTER or await unclassified_stocks(db):
            try:
                outcome.sectors = await load_sector_file(
                    db, await sources.sector_file(), today=today, source=SECTOR_SOURCE
                )
            except UniverseFetchError as exc:
                db.add(
                    _provenance(PIPELINE_SECTORS, SECTOR_SOURCE, "failed", moment, error=str(exc))
                )
                outcome.problems.append(str(exc))
            except UniverseFormatError as exc:
                outcome.problems.append(str(exc))
            await db.commit()

        if cross_check_source is not None:
            try:
                outcome.cross = cross_check(
                    listed, await cross_check_source(), source=cross_check_name
                )
            except Exception as exc:  # noqa: BLE001 - a cross-check that cannot run is said, not fatal
                logger.warning("fo_universe.cross_check_failed", error=str(exc))
            if outcome.cross is not None:
                await _record_cross_check(db, outcome.cross, moment)
                await sync_conditions_safely(
                    db,
                    source="event",
                    prefix=ALERT_CROSS_CHECK,
                    present=[] if outcome.cross.agrees else [_cross_check_alert(outcome.cross)],
                )

    await sync_conditions_safely(
        db,
        source="event",
        prefix=ALERT_FETCH,
        present=[_fetch_alert(outcome.problems)] if outcome.problems else [],
    )
    logger.info(
        "fo_universe.refreshed",
        listed=outcome.listed,
        problems=len(outcome.problems),
        cross_check_agrees=outcome.cross.agrees if outcome.cross else None,
    )
    return outcome


async def _record_cross_check(db: AsyncSession, cross: CrossCheck, started: datetime) -> None:
    """Kept on the newest successful list run, where the console reads it."""
    row = (
        await db.execute(
            select(MarketDataProvenance)
            .where(
                MarketDataProvenance.pipeline == PIPELINE_LIST,
                MarketDataProvenance.status == "success",
            )
            .order_by(MarketDataProvenance.completed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        row.details = {**(row.details or {}), "cross_check": cross.as_details()}
        await db.commit()


def _fetch_alert(problems: list[str]) -> AlertCandidate:
    return AlertCandidate(
        key=ALERT_FETCH,
        kind="fo_universe_not_refreshed",
        severity="warning",
        title="The F&O list could not be refreshed",
        detail=(
            "; ".join(problems)[:900]
            + ". The Screener keeps the list it has. Upload the file in Settings > F&O stocks "
            "if the download keeps failing."
        ),
    )


def _cross_check_alert(cross: CrossCheck) -> AlertCandidate:
    parts = []
    if cross.missing_there:
        parts.append(f"{cross.source} has no futures for {', '.join(cross.missing_there[:20])}")
    if cross.only_there:
        parts.append(f"NSE's list does not have {', '.join(cross.only_there[:20])}")
    return AlertCandidate(
        key=ALERT_CROSS_CHECK,
        kind="fo_universe_disagreement",
        severity="warning",
        title=f"NSE's F&O list and the {cross.source} disagree",
        detail="; ".join(parts) + ". The Screener follows NSE's list; check which is right.",
    )
