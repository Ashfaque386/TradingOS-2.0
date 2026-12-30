"""The minute Screener: the F&O universe's quotes every 5 seconds in session, the boards every
minute (docs/orderblock-analysis.md 2.11, phase (c)).

Each sweep asks the broker for every stock and its near and next month futures (about 660
instruments, two quote calls of 500) through the shared rate limiter, and feeds one minute-bar
builder per stock. A few seconds after each minute closes, every stock is analysed
(src.engine.screener.analyze) on today's bars and its baselines, the boards are ranked, and the
snapshot is kept in memory, written to Redis for the API and the `/ws/screener` channel, and
appended to the day's snapshot file in the data lake. After the close, the session's official
minute candles replace the sampled bars and are kept, with each stock's closing futures OI and its
unmitigated order blocks: they become the next sessions' relative-volume curve, OI baseline and
prior-session zones.

**Analytics only.** The service reads quotes and candles through `QuoteReader`, which has no order
method at all; it never imports the order, risk-gate, kill-switch or risk-limit modules
(tests/test_screener_import_closure.py). What it computes is not advice.

Honest states, never generated prices: switched off; no broker connected; the broker's token has
expired (it does each morning around 06:00 IST); market closed (the last session's final snapshot,
labelled as such); preparing; and, per stock, warming up, stale, or missing components by name.
"""

import asyncio
import json
from array import array
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.brokers.base import (
    MAX_QUOTE_BATCH_SIZE,
    BrokerQuote,
    Candle,
    CandleInterval,
    FuturesContract,
)
from src.brokers.kite_stream import KiteStream
from src.brokers.kite_ticker import KiteTick
from src.core.config import get_settings
from src.data.nse_calendar import is_nse_trading_day
from src.data.session_clock import SessionWindow, session_at, sessions_on
from src.engine.daytrade.derivatives import INDICES
from src.engine.screener.analyze import Baselines, SymbolAnalysis, analyze
from src.engine.screener.bar_builder import (
    IST,
    BarAgreement,
    MinuteBarBuilder,
    QuoteSample,
    agreement,
    bars_from_candles,
    merge_session,
    minute_start,
    session_minute,
)
from src.engine.screener.bars import Bar
from src.engine.screener.baselines import (
    OI_SESSIONS,
    RVOL_SESSIONS,
    DailyBar,
    daily_atr,
    mean_curve,
    oi_baseline,
    reference,
    running_volume,
)
from src.engine.screener.levels import Reference
from src.engine.screener.order_blocks import OrderBlock
from src.engine.screener.overview import breadth, overview_point, sector_view
from src.engine.screener.params import PARTIAL_DATA_SHARE, STALE_AFTER_MINUTES
from src.engine.screener.ranking import BoardRow, Boards, rank_boards
from src.models.fo_underlying import FoUnderlying

logger = structlog.get_logger(__name__)

DISCLAIMER = (
    "Analytics, not investment advice. The score describes how strong and clean a stock's move "
    "has been so far today; it does not predict prices. Check every level on your own chart "
    "before acting."
)
# A stock whose daily candles did not come (a broker's timeout) is asked for again, after the rest.
BASELINE_RETRIES = 2
BASELINE_RETRY_WAIT_SECONDS = 20.0
DAILY_HISTORY_DAYS = 45  # calendar days of daily candles: 15+ trading days for the daily ATR
# History backfill (docs/screener-method.md section 6): the sessions the volume and OI baselines
# need, from the broker's official candles, when the store does not have them yet.
# 20 sessions for the volume curve, 21 for the OI baseline's 20 day-to-day changes.
BACKFILL_SESSIONS = max(RVOL_SESSIONS, OI_SESSIONS + 1)
BACKFILL_LOOKBACK_DAYS = 45  # calendar days searched for those sessions
BACKFILL_DAYS_PER_CALL = 5  # minute candles fetched per stock per call (memory stays bounded)
STORED_SESSIONS = 25  # sessions of minute bars and closing OI kept for the baselines
# A stock with fewer kept sessions than this has no volume baseline and no odds (the Time Machine
# needs as many full ones): its own past sessions are downloaded (`add_missing_sessions`).
ENOUGH_SESSIONS = RVOL_SESSIONS
# The stream is trusted while a tick has arrived within this many seconds (two polling cycles);
# otherwise the 5-second poll runs. In session the F&O universe ticks many times a second.
STREAM_QUIET_SECONDS = 10.0
# After the stream could not be set up (instrument tokens unavailable), when to try again.
STREAM_RETRY_SECONDS = 60.0
POLLING_DETAIL = "Quotes are read every 5 seconds."
# How long after a minute ends its official candle is taken as complete.
CANDLE_SETTLE_SECONDS = 5
# How long after a day's set-up begins its first quotes may arrive, so which minute was cut short.
FIRST_SAMPLE_SECONDS = 10
# While the stream feeds the bars, the futures' quotes are still read this often for their OI:
# whether Kite's full-mode ticks carry a future's OI is unverified (open question O5), and one
# batch call a minute keeps the OI input either way.
OI_READ_SECONDS = 60.0


class StreamTokenReader(Protocol):
    """A reader that can name the market-data stream's instrument tokens (Zerodha's)."""

    async def stream_tokens(self, symbols: Sequence[str]) -> dict[str, int]: ...


class QuoteReader(Protocol):
    """The broker calls the Screener may make: reads only. An adapter passes for one, but the
    Screener holds it as this type, which has no order method to call."""

    async def get_quotes(
        self, symbols: Sequence[str], *, batch_size: int = ...
    ) -> dict[str, BrokerQuote]: ...

    async def get_historical_candles(
        self, symbol: str, interval: CandleInterval, start: date, end: date
    ) -> list[Candle]: ...

    async def get_futures_contracts(self, underlying: str) -> list[FuturesContract]: ...


@dataclass(frozen=True, slots=True)
class Member:
    symbol: str
    sector: str | None
    futures: tuple[str, ...]  # near and next month, in our `NFO:...FUT` names; () if unknown


# ---- what is kept on disk ----


def _bar_row(bar: Bar) -> list[Any]:
    return [bar.ts.isoformat(), bar.open, bar.high, bar.low, bar.close, bar.volume, bar.oi]


def _row_bar(row: list[Any]) -> Bar:
    o, h, low, c, v = (float(x) for x in row[1:6])
    oi = None if row[6] is None else float(row[6])
    return Bar(datetime.fromisoformat(row[0]), o, h, low, c, v, oi)


def _baselines_row(b: Baselines) -> dict[str, Any]:
    """Everything `analyze` was given for the day, so a stored session analyses exactly as it did
    at the close (the closed-market detail matches the final board)."""
    return {
        "daily_atr": b.daily_atr,
        "prev_close": b.prev_close,
        "reference": asdict(b.reference),
        "volume_curve": [round(v, 1) for v in b.volume_curve],
        "oi_prev_close": b.oi_prev_close,
        "oi_median_abs_change": b.oi_median_abs_change,
        "prior_blocks": [asdict(block) for block in b.prior_blocks],
    }


def _row_baselines(row: dict[str, Any]) -> Baselines:
    return Baselines(
        daily_atr=row.get("daily_atr"),
        prev_close=row.get("prev_close"),
        reference=Reference(**row.get("reference", {})),
        volume_curve=tuple(row.get("volume_curve", ())),
        oi_prev_close=row.get("oi_prev_close"),
        oi_median_abs_change=row.get("oi_median_abs_change"),
        prior_blocks=tuple(OrderBlock(**b) for b in row.get("prior_blocks", ())),
    )


@dataclass(frozen=True, slots=True)
class SessionDigest:
    """What the next days' baselines need of one stored session: a few numbers a stock, where the
    session file holds 375 bars a stock."""

    day: date
    volumes: dict[str, Sequence[float]]  # each stock's cumulative volume to each minute
    closing_oi: dict[str, float]
    blocks: dict[str, list[dict[str, Any]]]


def _digest(payload: dict[str, Any]) -> SessionDigest:
    minutes: dict[str, int] = {}  # every stock has the same 375 stamps: each is read once

    def minute_of(stamp: str) -> int:
        if stamp not in minutes:
            minutes[stamp] = session_minute(datetime.fromisoformat(stamp))
        return minutes[stamp]

    return SessionDigest(
        day=date.fromisoformat(payload["day"]),
        volumes={
            symbol: array("d", running_volume((minute_of(r[0]), float(r[5])) for r in rows))
            for symbol, rows in payload["bars"].items()
            if rows
        },
        closing_oi={s: float(oi) for s, oi in payload.get("closing_oi", {}).items()},
        blocks=payload.get("blocks", {}),
    )


class ScreenerStore:
    """`<data lake>/screener/`: `sessions/YYYY-MM-DD.json` (each session's official minute bars,
    closing futures OI and unmitigated order blocks per stock), `added_sessions/YYYY-MM-DD.json`
    (the bars of stocks that session's file does not have: they joined the F&O list later) and
    `snapshots/YYYY/MM/DD.ndjson` (every minute's snapshot, for the closed-market board, the
    journal and validation)."""

    def __init__(self, root: Path):
        self.root = root
        # Each session file's feed check, by file and its (mtime, size): a session file holds every
        # stock's minute bars, so it is parsed once per change, not on every request.
        self._checks: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        # Each session file's digest, kept the same way.
        self._digests: dict[Path, tuple[tuple[int, int], SessionDigest]] = {}

    def _session_path(self, day: date) -> Path:
        return self.root / "sessions" / f"{day.isoformat()}.json"

    def _snapshot_path(self, day: date) -> Path:
        return self.root / "snapshots" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}.ndjson"

    def prune_snapshots(self, before: date) -> int:
        """Removes the snapshot files of days before `before` (and folders left empty). The kept
        sessions are never touched: the baselines come from them. Returns the files removed."""
        removed = 0
        for path in sorted((self.root / "snapshots").glob("*/*/*.ndjson")):
            try:
                day = date(int(path.parent.parent.name), int(path.parent.name), int(path.stem))
            except ValueError:
                continue  # not one of ours
            if day < before:
                path.unlink()
                removed += 1
        for folder in sorted((self.root / "snapshots").glob("*/*"), reverse=True) + sorted(
            (self.root / "snapshots").glob("*"), reverse=True
        ):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        return removed

    def has_session(self, day: date) -> bool:
        return self._session_path(day).is_file()

    # The indices' own minute bars (NIFTY, BANKNIFTY), kept beside the stocks' sessions in their
    # own files so the boards, baselines and validation, which read `sessions/`, never see them.
    # The orchestrator's playbooks read both (src.orchestrator.sources).

    def _index_path(self, day: date) -> Path:
        return self.root / "index_sessions" / f"{day.isoformat()}.json"

    def has_index_session(self, day: date) -> bool:
        return self._index_path(day).is_file()

    def save_index_session(
        self, day: date, bars: dict[str, list[Bar]], *, backfilled: bool = False
    ) -> None:
        path = self._index_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "day": day.isoformat(),
            "backfilled": backfilled,
            "bars": {s: [_bar_row(b) for b in rows] for s, rows in bars.items()},
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)

    # The past sessions of a stock that was not on the F&O list then. A session file is the record
    # of what the Screener saw that day and is never written again, so these are kept apart; the
    # volume baselines and the orchestrator's odds read both.

    def _added_path(self, day: date) -> Path:
        return self.root / "added_sessions" / f"{day.isoformat()}.json"

    def _added_rows(self, day: date) -> dict[str, list[list[Any]]]:
        path = self._added_path(day)
        if not path.is_file():
            return {}
        rows: dict[str, list[list[Any]]] = json.loads(path.read_text(encoding="utf-8"))["bars"]
        return rows

    def save_added_session(self, day: date, bars: dict[str, list[Bar]]) -> None:
        """Beside the stocks already added for that day."""
        path = self._added_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = {s: [_bar_row(b) for b in held] for s, held in bars.items()}
        payload = {
            "day": day.isoformat(),
            "backfilled": True,
            "bars": {**self._added_rows(day), **rows},
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)

    def save_session(
        self,
        day: date,
        bars: dict[str, list[Bar]],
        closing_oi: dict[str, float],
        blocks: dict[str, list[OrderBlock]],
        baselines: dict[str, Baselines] | None = None,
        *,
        recovered: bool = False,
        backfilled: bool = False,
        bar_check: dict[str, Any] | None = None,
    ) -> None:
        path = self._session_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "day": day.isoformat(),
            "recovered": recovered,
            "backfilled": backfilled,
            # How the in-session bars compared with the official candles (close_session); None
            # for a backfilled session, which never had in-session bars.
            "bar_check": bar_check,
            "bars": {s: [_bar_row(b) for b in rows] for s, rows in bars.items()},
            "closing_oi": closing_oi,
            "blocks": {s: [asdict(b) for b in rows] for s, rows in blocks.items()},
            "baselines": {s: _baselines_row(b) for s, b in (baselines or {}).items()},
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)

    def feed_checks(self, limit: int = STORED_SESSIONS) -> list[dict[str, Any]]:
        """The kept sessions' feed checks, newest first: day, recovered, backfilled and
        `bar_check` (None where the session has none: backfilled, or kept before phase g6)."""
        folder = self.root / "sessions"
        if not folder.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(folder.glob("*.json"), reverse=True)[:limit]:
            try:
                stat = path.stat()
                key = (stat.st_mtime_ns, stat.st_size)
                held = self._checks.get(path.name)
                if held is None or held[0] != key:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    held = (
                        key,
                        {
                            "day": payload.get("day", path.stem),
                            "recovered": bool(payload.get("recovered", False)),
                            "backfilled": bool(payload.get("backfilled", False)),
                            "stocks": len(payload.get("bars", {})),
                            "bar_check": payload.get("bar_check"),
                        },
                    )
                    self._checks[path.name] = held
            except (OSError, ValueError):
                logger.warning("screener.session_file_unreadable", file=path.name)
                continue
            out.append(dict(held[1]))
        return out

    def last_session(self) -> dict[str, Any] | None:
        stored = self.sessions_before(date.max, limit=1)
        return stored[-1] if stored else None

    def sessions_before(self, day: date, limit: int = STORED_SESSIONS) -> list[dict[str, Any]]:
        folder = self.root / "sessions"
        if not folder.is_dir():
            return []
        names = sorted(p.name for p in folder.glob("*.json") if p.stem < day.isoformat())
        out = []
        for name in names[-limit:]:
            try:
                out.append(json.loads((folder / name).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                logger.warning("screener.session_file_unreadable", file=name)
        return out

    def digests_before(self, day: date, limit: int = STORED_SESSIONS) -> list[SessionDigest]:
        """The digests of the last `limit` sessions before `day`, oldest first. The files are large
        (about 165 MB for 24 sessions, some seconds of work), so one is read at a time, only when
        it is new or has changed, and never on the event loop: call this from a worker thread."""
        folder = self.root / "sessions"
        if not folder.is_dir():
            return []
        paths = sorted(p for p in folder.glob("*.json") if p.stem < day.isoformat())[-limit:]
        held: dict[Path, tuple[tuple[int, int], SessionDigest]] = {}

        def read(path: Path) -> SessionDigest | None:
            try:
                stat = path.stat()
                key = (stat.st_mtime_ns, stat.st_size)
                known = self._digests.get(path)
                if known is None or known[0] != key:
                    known = (key, _digest(json.loads(path.read_text(encoding="utf-8"))))
                held[path] = known
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                logger.warning("screener.session_file_unreadable", file=path.name)
                return None
            return known[1]

        out: list[SessionDigest] = []
        for path in paths:
            digest = read(path)
            if digest is None:
                continue
            extra = self.root / "added_sessions" / path.name
            added = read(extra) if extra.is_file() else None
            if added is not None:  # what the session's own file says of a stock wins
                digest = replace(digest, volumes={**added.volumes, **digest.volumes})
            out.append(digest)
        self._digests = held
        return out

    def append_snapshot(self, day: date, snapshot: dict[str, Any]) -> None:
        path = self._snapshot_path(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(snapshot) + "\n")

    def snapshot_at(self, moment: datetime) -> dict[str, Any] | None:
        """The board as it stood at `moment`: the newest snapshot of that IST day whose `as_of` is
        not after it. None when the day has no snapshot file or none yet at that minute."""
        day = moment.astimezone(IST).date()
        try:
            lines = self._snapshot_path(day).read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        chosen: dict[str, Any] | None = None
        for line in lines:
            if not line.strip():
                continue
            snapshot: dict[str, Any] = json.loads(line)
            as_of = snapshot.get("as_of")
            if as_of and datetime.fromisoformat(as_of) <= moment:
                chosen = snapshot
        return chosen

    def last_snapshot(self) -> dict[str, Any] | None:
        files = sorted((self.root / "snapshots").glob("*/*/*.ndjson"))
        for path in reversed(files):
            try:
                lines = path.read_text(encoding="utf-8").strip().splitlines()
            except OSError:
                continue
            if lines:
                parsed: dict[str, Any] = json.loads(lines[-1])
                return parsed
        return None


def default_store() -> ScreenerStore:
    return ScreenerStore(Path(get_settings().data_lake_path) / "screener")


# ---- the service ----


def futures_oi(member: Member, quotes: dict[str, BrokerQuote]) -> float | None:
    """Near plus next month OI, so the monthly roll does not read as unwinding; None unless the
    broker sent a positive OI for every one of the stock's futures."""
    if not member.futures:
        return None
    total = 0.0
    for symbol in member.futures:
        quote = quotes.get(symbol)
        if quote is None or not quote.open_interest or quote.open_interest <= 0:
            return None
        total += quote.open_interest
    return total


@dataclass
class _SymbolState:
    builder: MinuteBarBuilder = field(default_factory=MinuteBarBuilder)
    official: list[Bar] = field(default_factory=list)
    baselines: Baselines = field(default_factory=Baselines)
    oi_now: float | None = None
    last_sample_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class _Work:
    """One stock's inputs to its minute analysis: copies, safe to read off the event loop."""

    member: Member
    bars: list[Bar]
    baselines: Baselines
    oi_now: float | None


def _analyse_all(work: list[_Work]) -> dict[str, SymbolAnalysis]:
    return {w.member.symbol: analyze(w.bars, w.baselines, oi_now=w.oi_now) for w in work}


@dataclass
class ScreenerStatus:
    state: str = "off"  # off | no_broker | token_expired | closed | preparing | running | idle
    detail: str = "The minute Screener is switched off (Settings > Screener)."
    broker: str | None = None
    session: str | None = None
    universe: int = 0
    last_sweep_at: str | None = None
    last_minute_at: str | None = None
    baselines_ready: bool = False
    stale: int = 0
    partial_data: bool = False
    # How prices are being read now: "polling" (quotes every 5 s) or "streaming" (Kite's
    # WebSocket). `feed_detail` says why it is polling when the operator chose streaming.
    feed: str = "polling"
    feed_detail: str = ""
    last_tick_at: str | None = None


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(IST).isoformat() if moment is not None else None


def recent_trading_days(day: date, sessions: int, lookback_days: int) -> list[date]:
    """The last `sessions` trading days before `day`, oldest first, searched over `lookback_days`
    calendar days. Holidays are skipped by the NSE calendar."""
    recent: list[date] = []
    cursor = day - timedelta(days=1)
    while len(recent) < sessions and cursor >= day - timedelta(days=lookback_days):
        if is_nse_trading_day(cursor):
            recent.append(cursor)
        cursor -= timedelta(days=1)
    return recent[::-1]


class MinuteScreener:
    def __init__(self, store: ScreenerStore | None = None):
        self.store = store or default_store()
        self.status = ScreenerStatus()
        self.day: date | None = None
        self.members: list[Member] = []
        self.symbols: dict[str, _SymbolState] = {}
        self.analyses: dict[str, SymbolAnalysis] = {}
        self.boards: Boards | None = None
        self.snapshot: dict[str, Any] | None = None
        self._prepare_lock = asyncio.Lock()
        self._closed_day: date | None = None
        self._baseline_task: asyncio.Task[None] | None = None
        self._warmed_day: date | None = None
        # False while the minutes missed at the start are still being read back
        # (load_missed_minutes); the desk chooses its stocks only after that.
        self.minutes_whole = True
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        # The market-data stream (phase g6), when the operator chose it.
        self.stream: KiteStream | None = None
        self.stream_factory: Callable[..., KiteStream] = KiteStream
        self._stream_key: tuple[Any, ...] | None = None
        self._stream_retry_at: datetime | None = None
        self._stream_index: dict[int, tuple[str, str | None]] = {}  # token -> (stock, future)
        # The latest positive OI per future, from whichever spoke last: a polled quote, a stream
        # tick, or the minute's futures read while streaming.
        self._future_oi: dict[str, float] = {}
        self._oi_read_at: datetime | None = None
        self._by_symbol: dict[str, Member] = {}
        # Samples fed to the bar builders today, by feed (the close compares their bars).
        self.samples: dict[str, int] = {"polling": 0, "streaming": 0}
        # The indices' minute bars, for the orchestrator's index playbooks (not on the boards).
        self.indices: dict[str, MinuteBarBuilder] = {}
        self.index_official: dict[str, list[Bar]] = {}

    # -- the day's set-up --

    async def load_universe(self, db: AsyncSession, reader: QuoteReader, day: date) -> list[Member]:
        rows = (
            await db.execute(
                select(FoUnderlying)
                .where(FoUnderlying.listed, FoUnderlying.kind == "stock")
                .order_by(FoUnderlying.symbol)
            )
        ).scalars()
        members: list[Member] = []
        for row in rows:
            try:
                contracts = await reader.get_futures_contracts(row.symbol)
            except Exception as exc:  # one stock's futures must not stop the rest
                logger.warning("screener.futures_unresolved", symbol=row.symbol, error=str(exc))
                contracts = []
            months = sorted((c for c in contracts if c.expiry >= day), key=lambda c: c.expiry)
            futures = tuple(c.symbol for c in months[:2])
            members.append(Member(row.symbol, row.sector, futures))
        return members

    async def warm_history(self, now: datetime) -> None:
        """Before the open, once a day: reads the stored sessions the day's baselines come from.
        Read at the first sweep instead, they held the whole app for 18 seconds from 09:15:05
        (28 December 2026): no prices, no trade watched, an alert lost."""
        local = now.astimezone(IST)
        day = local.date()
        if self._warmed_day == day or self.day == day:
            return
        if not any(window.opens > local.time() for window in sessions_on(day)):
            return
        self._warmed_day = day
        await asyncio.to_thread(self.store.digests_before, day)

    def start_day(
        self, day: date, members: list[Member], history: list[SessionDigest] | None = None
    ) -> None:
        """`history`: the stored sessions before `day`, when the caller has read them (the live
        sweep does, on a worker thread); read here otherwise."""
        self.day = day
        self.members = members
        self.symbols = {m.symbol: _SymbolState() for m in members}
        self._by_symbol = {m.symbol: m for m in members}
        self._future_oi = {}
        self._oi_read_at = None
        self.samples = {"polling": 0, "streaming": 0}
        self.indices = {i: MinuteBarBuilder() for i in INDICES}
        self.index_official = {}
        self.analyses = {}
        self.boards = None
        self.status.universe = len(members)
        self.status.baselines_ready = False
        if history is None:
            history = self.store.digests_before(day)
        for member in members:
            state = self.symbols[member.symbol]
            state.baselines = self._stored_baselines(member.symbol, day, history)

    def _stored_baselines(self, symbol: str, day: date, history: list[SessionDigest]) -> Baselines:
        oi = oi_baseline(
            [(s.day, s.closing_oi[symbol]) for s in history if symbol in s.closing_oi], day
        )
        prior: tuple[OrderBlock, ...] = ()
        if history and symbol in history[-1].blocks:
            prior = tuple(OrderBlock(**b) for b in history[-1].blocks[symbol])
        return Baselines(
            volume_curve=mean_curve([s.volumes[symbol] for s in history if symbol in s.volumes]),
            oi_prev_close=oi.prev_close,
            oi_median_abs_change=oi.median_abs_change,
            prior_blocks=prior,
        )

    async def _official_so_far(self, reader: QuoteReader, symbol: str, day: date) -> list[Bar]:
        """Today's official minute candles up to the last finished minute. The broker also lists
        the minute still being traded, and an official bar wins over the sampled one, so half a
        minute kept here would stand until the close."""
        candles = await reader.get_historical_candles(symbol, "minute", day, day)
        forming = minute_start(self.clock() - timedelta(seconds=CANDLE_SETTLE_SECONDS))
        return [b for b in bars_from_candles(candles, day) if b.ts < forming]

    async def load_missed_minutes(self, reader: QuoteReader, day: date, now: datetime) -> None:
        """The official candles up to and including the minute the sweeps started in (at `now`).
        The bar builder never keeps that minute (it cannot know what it missed of it), and the
        first sweep of a day comes just after the open, so without this the day has no 09:15 bar:
        from 21 to 28 December 2026 the desk's 15-minute opening range was the ten minutes from
        09:20. Only the symbols still without it are read: all of them on a day started on time
        (about 75 seconds at the broker's historical-data rate, done well before 09:30), and after
        a later start those read before that minute was over."""
        first = minute_start(now + timedelta(seconds=FIRST_SAMPLE_SECONDS))
        wait = first + timedelta(minutes=1, seconds=CANDLE_SETTLE_SECONDS) - self.clock()
        if wait > timedelta(0):
            await asyncio.sleep(wait.total_seconds())
        read = failed = 0
        for symbol in [*(m.symbol for m in self.members), *self.indices]:
            index = symbol in self.indices
            held = self.index_official.get(symbol) if index else self.symbols[symbol].official
            if held and held[-1].ts >= first:
                continue
            try:
                bars = await self._official_so_far(reader, symbol, day)
            except Exception as exc:  # this symbol stays short of a bar, and the desk says so
                logger.warning("screener.missed_minutes_failed", symbol=symbol, error=str(exc))
                failed += 1
                continue
            if index:
                self.index_official[symbol] = bars
            else:
                self.symbols[symbol].official = bars
            read += 1
        logger.info("screener.missed_minutes_loaded", symbols=read, failed=failed)

    async def load_daily_baselines(
        self, reader: QuoteReader, day: date, now: datetime
    ) -> list[Member]:
        """Daily candles for the daily ATR and the reference levels, and today's official minute
        candles so far when the Screener starts after the open. Slow (one or two calls per stock,
        at the broker's historical-data rate): it runs once a day, beside the sweeps. Returns the
        stocks it could not load, for `retry_daily_baselines`."""
        failed = await self._load_baselines(reader, day, now, self.members)
        opened = datetime.combine(day, datetime.min.time(), tzinfo=IST).replace(hour=9, minute=16)
        if now.astimezone(IST) >= opened:  # the indices' minutes so far, as for the stocks
            for symbol in self.indices:
                try:
                    self.index_official[symbol] = await self._official_so_far(reader, symbol, day)
                except Exception as exc:
                    logger.warning("screener.index_baseline_failed", symbol=symbol, error=str(exc))
        self.status.baselines_ready = True
        return failed

    async def retry_daily_baselines(
        self, reader: QuoteReader, day: date, now: datetime, failed: Sequence[Member]
    ) -> list[Member]:
        """The stocks whose daily candles did not come, asked for again up to `BASELINE_RETRIES`
        times; returns those that still have none."""
        left = list(failed)
        for turn in range(BASELINE_RETRIES):
            if not left or self.day != day:
                break
            if turn:
                await asyncio.sleep(BASELINE_RETRY_WAIT_SECONDS)
            asked = len(left)
            left = await self._load_baselines(reader, day, now, left)
            logger.info(
                "screener.baselines_retried", asked=asked, loaded=asked - len(left),
                still_missing=[m.symbol for m in left][:20],
            )  # fmt: skip
        return left

    async def _load_baselines(
        self, reader: QuoteReader, day: date, now: datetime, members: Sequence[Member]
    ) -> list[Member]:
        start = day - timedelta(days=DAILY_HISTORY_DAYS)
        opened = datetime.combine(day, datetime.min.time(), tzinfo=IST).replace(hour=9, minute=16)
        failed: list[Member] = []
        for member in members:
            state = self.symbols.get(member.symbol)
            if state is None:
                continue
            try:
                candles = await reader.get_historical_candles(
                    member.symbol, "day", start, day - timedelta(days=1)
                )
                daily = [
                    DailyBar(c.timestamp.date(), c.open, c.high, c.low, c.close, float(c.volume))
                    for c in candles
                ]
                ref = reference(daily, day)
                prev = [b for b in daily if b.day < day]
                state.baselines = Baselines(
                    daily_atr=daily_atr(daily, day),
                    prev_close=prev[-1].close if prev else None,
                    reference=ref,
                    volume_curve=state.baselines.volume_curve,
                    oi_prev_close=state.baselines.oi_prev_close,
                    oi_median_abs_change=state.baselines.oi_median_abs_change,
                    prior_blocks=state.baselines.prior_blocks,
                )
                if now.astimezone(IST) >= opened and not state.official:
                    state.official = await self._official_so_far(reader, member.symbol, day)
            except Exception as exc:  # a stock without history keeps its missing components
                logger.warning("screener.baseline_failed", symbol=member.symbol, error=str(exc))
                failed.append(member)
        return failed

    def backfill_days(
        self,
        day: date,
        sessions: int = BACKFILL_SESSIONS,
        lookback_days: int = BACKFILL_LOOKBACK_DAYS,
    ) -> list[date]:
        """The trading days, oldest first, among the last `sessions` before `day` (searched over
        `lookback_days` calendar days) that have no session file. Holidays are skipped by the NSE
        calendar; a day the broker turns out to have no candles for is simply not written."""
        recent = recent_trading_days(day, sessions, lookback_days)
        return [d for d in recent if not self.store.has_session(d)]

    async def _backfill_oi(
        self, reader: QuoteReader, day: date, days: list[date]
    ) -> dict[date, dict[str, float]]:
        """Each stock's closing futures OI (near plus next month, as `futures_oi` adds them live)
        on those of `days` that come after the last expiry. Before it, the then near month has
        expired and is no longer in the broker's instrument list, so those days get none: nothing
        is put in its place. A day is after the last expiry when today's third month has a candle
        on it (NSE lists that month the day after an expiry)."""
        out: dict[date, dict[str, float]] = {}
        start, end = days[0], days[-1]
        for member in self.members:
            try:
                contracts = await reader.get_futures_contracts(member.symbol)
                months = sorted((c for c in contracts if c.expiry >= day), key=lambda c: c.expiry)
                if len(months) < 3:
                    continue
                far = await reader.get_historical_candles(months[2].symbol, "day", start, end)
                listed = [c.timestamp.astimezone(IST).date() for c in far]
                if not listed:
                    continue
                since = min(listed)
                legs = []
                for contract in months[:2]:
                    candles = await reader.get_historical_candles(
                        contract.symbol, "day", since, end
                    )
                    legs.append(
                        {
                            c.timestamp.astimezone(IST).date(): float(c.open_interest)
                            for c in candles
                            if c.open_interest
                        }
                    )
                for d in set(legs[0]) & set(legs[1]):
                    if d in days:
                        out.setdefault(d, {})[member.symbol] = legs[0][d] + legs[1][d]
            except Exception as exc:  # one stock's futures history must not stop the rest
                logger.warning("screener.backfill_oi_failed", symbol=member.symbol, error=str(exc))
        return out

    async def backfill_history(
        self,
        reader: QuoteReader,
        day: date,
        sessions: int = BACKFILL_SESSIONS,
        lookback_days: int = BACKFILL_LOOKBACK_DAYS,
    ) -> int:
        """Writes a session file, marked `backfilled`, for each of the last 21 trading days the
        store lacks: every stock's official 1-minute cash candles (for the volume baseline) and,
        where it can be known exactly, the closing futures OI. Never overwrites a session file.
        Returns the number of days written. Read-only at the broker, through its rate limiter.
        The validation download (screener_validation) asks for more sessions, into its own store."""
        await self.backfill_indices(reader, day, sessions, lookback_days)
        days = self.backfill_days(day, sessions, lookback_days)
        if not days or not self.members:
            return 0
        oi = await self._backfill_oi(reader, day, days)
        written = 0
        for i in range(0, len(days), BACKFILL_DAYS_PER_CALL):
            group = days[i : i + BACKFILL_DAYS_PER_CALL]
            bars: dict[date, dict[str, list[Bar]]] = {d: {} for d in group}
            failed = 0
            for member in self.members:
                try:
                    candles = await reader.get_historical_candles(
                        member.symbol, "minute", group[0], group[-1]
                    )
                except Exception as exc:  # a stock without history keeps its missing components
                    failed += 1
                    logger.warning("screener.backfill_failed", symbol=member.symbol, error=str(exc))
                    continue
                for d in group:
                    rows = bars_from_candles(
                        [c for c in candles if c.timestamp.astimezone(IST).date() == d], d
                    )
                    if rows:
                        bars[d][member.symbol] = rows
            for d in group:
                if bars[d] and not self.store.has_session(d):
                    self.store.save_session(d, bars[d], oi.get(d, {}), {}, None, backfilled=True)
                    written += 1
            if failed == len(self.members):
                # No history at all (no historical-data access, a broker outage): stop rather than
                # spend the rest of the rate budget on calls that fail. The next day tries again.
                logger.warning("screener.backfill_stopped", reason="every history call failed")
                break
        if written:
            await self._read_baselines_again(day, self.members)
        logger.info("screener.backfilled", days=written, of=len(days))
        return written

    async def _read_baselines_again(self, day: date, members: Sequence[Member]) -> None:
        """The volume and OI baselines, once more past sessions are kept."""
        history = await asyncio.to_thread(self.store.digests_before, day)
        for member in members:
            state = self.symbols.get(member.symbol)
            if state is None:
                continue
            stored = self._stored_baselines(member.symbol, day, history)
            state.baselines = replace(
                state.baselines,
                volume_curve=stored.volume_curve,
                oi_prev_close=stored.oi_prev_close,
                oi_median_abs_change=stored.oi_median_abs_change,
            )

    async def add_missing_sessions(self, reader: QuoteReader, day: date) -> dict[str, int]:
        """The past sessions of each stock the kept ones have too few of: one that has just joined
        the F&O list. `backfill_history` fills the days nobody has, so without this a new stock
        waited a month for its volume baseline and its odds (CUPID, GROWW and WOCKPHARMA, 30 Dec
        2026). Its official 1-minute candles of the last `STORED_SESSIONS` trading days are kept in
        files of their own; there was no future on it then, so it gets no past OI. Returns the days
        added for each stock. Nothing is asked while the store itself is that short: that is the
        backfill's work. Read-only at the broker, through its rate limiter."""
        history = await asyncio.to_thread(self.store.digests_before, day)
        if len(history) < ENOUGH_SESSIONS:
            return {}
        recent = recent_trading_days(day, STORED_SESSIONS, BACKFILL_LOOKBACK_DAYS)
        found: dict[date, dict[str, list[Bar]]] = {}
        added: dict[str, int] = {}
        for member in self.members:
            symbol = member.symbol
            kept = {digest.day for digest in history if symbol in digest.volumes}
            if len(kept) >= ENOUGH_SESSIONS:
                continue
            missing = [d for d in recent if d not in kept]
            added[symbol] = 0
            for i in range(0, len(missing), BACKFILL_DAYS_PER_CALL):
                group = missing[i : i + BACKFILL_DAYS_PER_CALL]
                try:
                    candles = await reader.get_historical_candles(
                        symbol, "minute", group[0], group[-1]
                    )
                except Exception as exc:  # what came before is kept; the next day asks again
                    logger.warning("screener.added_history_failed", symbol=symbol, error=str(exc))
                    break
                for d in group:
                    rows = bars_from_candles(
                        [c for c in candles if c.timestamp.astimezone(IST).date() == d], d
                    )
                    if rows:
                        found.setdefault(d, {})[symbol] = rows
                        added[symbol] += 1
        for d, bars in found.items():
            await asyncio.to_thread(self.store.save_added_session, d, bars)
        if found:
            await self._read_baselines_again(day, [m for m in self.members if added.get(m.symbol)])
        if added:
            logger.info("screener.sessions_added", stocks=added)
        return added

    async def backfill_indices(
        self,
        reader: QuoteReader,
        day: date,
        sessions: int = BACKFILL_SESSIONS,
        lookback_days: int = BACKFILL_LOOKBACK_DAYS,
        indices: Sequence[str] = INDICES,
    ) -> int:
        """An index session file for each recent trading day that has none: the indices' official
        1-minute candles. Read-only at the broker. A five-day group that brings back no index bar
        at all (no history access, a broker outage) stops it, rather than spend the rate budget;
        the next day tries again. Returns the number of days written."""
        recent = recent_trading_days(day, sessions, lookback_days)
        days = [d for d in recent if not self.store.has_index_session(d)]
        written = 0
        for i in range(0, len(days), BACKFILL_DAYS_PER_CALL):
            group = days[i : i + BACKFILL_DAYS_PER_CALL]
            bars: dict[date, dict[str, list[Bar]]] = {d: {} for d in group}
            for symbol in indices:
                try:
                    candles = await reader.get_historical_candles(
                        symbol, "minute", group[0], group[-1]
                    )
                except Exception as exc:
                    logger.warning("screener.index_backfill_failed", symbol=symbol, error=str(exc))
                    continue
                for d in group:
                    rows = bars_from_candles(
                        [c for c in candles if c.timestamp.astimezone(IST).date() == d], d
                    )
                    if rows:
                        bars[d][symbol] = rows
            if not any(bars[d] for d in group):
                logger.warning(
                    "screener.index_backfill_stopped", reason="no index history came back"
                )
                break
            for d in group:
                if bars[d]:
                    self.store.save_index_session(d, bars[d], backfilled=True)
                    written += 1
        if written:
            logger.info("screener.index_backfilled", days=written)
        return written

    async def prepare_history(self, reader: QuoteReader, day: date, now: datetime) -> None:
        """The day's background set-up: the daily baselines first (scores need them from 09:30),
        then the minutes missed at the start, then the stocks whose baselines did not come, then
        any missing history: whole days first, then the stocks new to the F&O list."""
        self.minutes_whole = False
        failed = await self.load_daily_baselines(reader, day, now)
        await self.load_missed_minutes(reader, day, now)
        self.minutes_whole = True
        await self.retry_daily_baselines(reader, day, now, failed)
        try:
            await self.backfill_history(reader, day)
        except Exception as exc:  # never stops the board; tried again on the next prepared day
            logger.warning("screener.backfill_aborted", error=str(exc))
        try:
            await self.add_missing_sessions(reader, day)
        except Exception as exc:  # the same
            logger.warning("screener.added_history_aborted", error=str(exc))

    # -- every 5 seconds --

    def instruments(self) -> list[str]:
        out: list[str] = []
        for m in self.members:
            out.append(m.symbol)
            out.extend(m.futures)
        out.extend(self.indices)
        return out

    def _index_sample(self, symbol: str, at: datetime, price: float) -> None:
        builder = self.indices.get(symbol)
        if builder is not None and price > 0:
            builder.add(QuoteSample(at, price))

    def index_bars(self, symbol: str) -> list[Bar]:
        """An index's minute bars so far today: the official candles once the session is closed,
        the sampled ones before."""
        builder = self.indices.get(symbol)
        if builder is None:
            return []
        return merge_session(self.index_official.get(symbol, []), builder.bars)

    async def sweep(self, reader: QuoteReader, now: datetime) -> None:
        quotes = await reader.get_quotes(self.instruments(), batch_size=MAX_QUOTE_BATCH_SIZE)
        self._keep_future_oi(quotes)
        stale_before = now - timedelta(minutes=STALE_AFTER_MINUTES)
        for member in self.members:
            state = self.symbols[member.symbol]
            quote = quotes.get(member.symbol)
            state.oi_now = futures_oi(member, quotes)
            # A quote the exchange last stamped minutes ago (a halted stock, a frozen feed) is not
            # a new sample: the stock gets no bar for the minute and goes stale on the board.
            # The bar keeps the minute's last futures OI, so a kept session can be replayed with
            # the OI the score saw (validation, docs/screener-validation.md).
            if quote is not None and (
                quote.exchange_time is None or quote.exchange_time >= stale_before
            ):
                state.builder.add(
                    QuoteSample(now, quote.last_price, quote.day_volume, state.oi_now)
                )
                state.last_sample_at = now
                self.samples["polling"] += 1
        stale_index = now - timedelta(minutes=STALE_AFTER_MINUTES)
        for symbol in self.indices:
            quote = quotes.get(symbol)
            if quote is not None and (
                quote.exchange_time is None or quote.exchange_time >= stale_index
            ):
                self._index_sample(symbol, now, quote.last_price)
        self.status.last_sweep_at = _iso(now)

    # -- the market-data stream (phase g6) --

    def _set_feed(self, feed: str, detail: str) -> None:
        self.status.feed, self.status.feed_detail = feed, detail

    def _keep_future_oi(self, quotes: dict[str, BrokerQuote]) -> None:
        for member in self.members:
            for symbol in member.futures:
                quote = quotes.get(symbol)
                if quote is not None and quote.open_interest and quote.open_interest > 0:
                    self._future_oi[symbol] = float(quote.open_interest)

    async def read_futures_oi(self, reader: QuoteReader, now: datetime) -> None:
        """While the stream feeds the bars: the futures' quotes, once every `OI_READ_SECONDS`,
        for their OI alone (no price sample). A failed read is logged and tried again a minute
        later; the stream carries on."""
        if self._oi_read_at is not None and (now - self._oi_read_at).total_seconds() < (
            OI_READ_SECONDS
        ):
            return
        self._oi_read_at = now
        futures = [f for m in self.members for f in m.futures]
        if not futures:
            return
        try:
            quotes = await reader.get_quotes(futures, batch_size=MAX_QUOTE_BATCH_SIZE)
        except Exception as exc:
            logger.warning("screener.futures_oi_read_failed", error=str(exc))
            return
        self._keep_future_oi(quotes)
        for member in self.members:
            self.symbols[member.symbol].oi_now = self._oi_from_stream(member)

    def _oi_from_stream(self, member: Member) -> float | None:
        """`futures_oi` from the latest OI kept per future (ticks or the minute's read): near
        plus next month, None unless every one of the stock's futures has a positive OI."""
        if not member.futures:
            return None
        total = 0.0
        for symbol in member.futures:
            oi = self._future_oi.get(symbol)
            if not oi or oi <= 0:
                return None
            total += oi
        return total

    def on_ticks(self, ticks: Sequence[KiteTick], received_at: datetime) -> None:
        """The stream's ticks, on the event loop: a future's tick updates its OI, a stock's tick
        is one sample for its bar builder, timed when it arrived (as a polled quote is timed
        when it was asked for). A tick the exchange stamped minutes ago is not a sample, as in
        the poll."""
        stale_before = received_at - timedelta(minutes=STALE_AFTER_MINUTES)
        stocks: list[tuple[str, KiteTick]] = []
        oi_changed: set[str] = set()
        for tick in ticks:
            entry = self._stream_index.get(tick.token)
            if entry is None:
                continue
            stock, future = entry
            if future is None:
                stocks.append((stock, tick))
            elif tick.oi:
                self._future_oi[future] = float(tick.oi)
                oi_changed.add(stock)
        for stock in oi_changed:
            state, member = self.symbols.get(stock), self._by_symbol.get(stock)
            if state is not None and member is not None:
                state.oi_now = self._oi_from_stream(member)
        for stock, tick in stocks:
            if stock in self.indices:
                if tick.exchange_time is None or tick.exchange_time >= stale_before:
                    self._index_sample(stock, received_at, tick.last_price)
                continue
            state = self.symbols.get(stock)
            if state is None or (
                tick.exchange_time is not None and tick.exchange_time < stale_before
            ):
                continue
            volume = float(tick.volume) if tick.volume is not None else None
            state.builder.add(QuoteSample(received_at, tick.last_price, volume, state.oi_now))
            state.last_sample_at = received_at
            self.samples["streaming"] += 1
        self.status.last_tick_at = _iso(received_at)

    async def stop_stream(self) -> None:
        stream, self.stream = self.stream, None
        self._stream_key = None
        if stream is not None:
            await stream.stop()
            logger.info("screener.stream_stopped")

    async def ensure_feed(self, reader: QuoteReader, now: datetime) -> bool:
        """Starts, keeps or stops the stream as the operating value says. Returns whether the
        5-second poll should run: always with `polling`, and with `streaming` whenever the stream
        is not delivering (connecting, reconnecting, refused, or quiet)."""
        if get_settings().screener_feed != "streaming":
            await self.stop_stream()
            self._set_feed("polling", "")
            return True
        configured = _first_broker()
        if configured is None or configured[0] != "zerodha" or self.day is None:
            await self.stop_stream()
            self._set_feed(
                "polling",
                "Streaming reads Zerodha's feed only; the connected broker is read every 5 "
                "seconds.",
            )
            return True
        credentials = configured[1]
        key = (self.day, credentials.api_key, credentials.access_token)
        if self._stream_key != key:
            await self.stop_stream()
            if self._stream_retry_at is not None and now < self._stream_retry_at:
                return True
            if not await self._start_stream(reader, credentials, key, now):
                return True
        stream = self.stream
        if stream is None:
            return True
        if stream.healthy(now, STREAM_QUIET_SECONDS):
            self._set_feed("streaming", "")
            return False
        state = stream.status.state
        why = {
            "connecting": "is connecting",
            "reconnecting": "is reconnecting after a drop",
            "refused": "was refused by Zerodha (reconnect the broker in Settings > Brokers)",
            "stopped": "is stopped",
        }.get(state, "has delivered nothing for a while")
        if state == "streaming":
            why = f"has delivered nothing for over {STREAM_QUIET_SECONDS:.0f} seconds"
        self._set_feed("polling", f"The live stream {why}. {POLLING_DETAIL}")
        return True

    async def _start_stream(
        self, reader: QuoteReader, credentials: Any, key: tuple[Any, ...], now: datetime
    ) -> bool:
        tokens_of = getattr(reader, "stream_tokens", None)
        try:
            if tokens_of is None:
                raise NotImplementedError("the broker reader names no stream tokens")
            tokens: dict[str, int] = await tokens_of(self.instruments())
        except Exception as exc:  # polling carries on; try again in a minute
            self._stream_retry_at = now + timedelta(seconds=STREAM_RETRY_SECONDS)
            self._set_feed("polling", f"The live stream could not start ({exc}). {POLLING_DETAIL}")
            logger.warning("screener.stream_unavailable", error=str(exc))
            return False
        index: dict[int, tuple[str, str | None]] = {}
        for member in self.members:
            if member.symbol in tokens:
                index[tokens[member.symbol]] = (member.symbol, None)
            for future in member.futures:
                if future in tokens:
                    index[tokens[future]] = (member.symbol, future)
        for symbol in self.indices:
            if symbol in tokens:
                index[tokens[symbol]] = (symbol, None)
        if not index:
            self._stream_retry_at = now + timedelta(seconds=STREAM_RETRY_SECONDS)
            self._set_feed(
                "polling", f"No instrument of the universe has a stream token. {POLLING_DETAIL}"
            )
            return False
        self._stream_index = index
        self._stream_retry_at = None
        self.stream = self.stream_factory(
            api_key=credentials.api_key,
            access_token=credentials.access_token,
            tokens=list(index),
            on_ticks=self.on_ticks,
        )
        self.stream.start()
        self._stream_key = key
        logger.info("screener.stream_started", instruments=len(index))
        return True

    # -- every minute --

    def session_bars(self, symbol: str) -> list[Bar]:
        state = self.symbols[symbol]
        return merge_session(state.official, state.builder.bars)

    def _collect(
        self, now: datetime, market_until: datetime | None
    ) -> tuple[list[_Work], dict[str, str]]:
        """On the event loop: complete each stock's minute and take a copy of its bars. A stock
        whose last bar is more than two minutes older than the market's (`market_until`, the
        minute's cutoff by default) is stale."""
        stale_before = (market_until or minute_start(now)) - timedelta(minutes=STALE_AFTER_MINUTES)
        work: list[_Work] = []
        excluded: dict[str, str] = {}
        for builder in self.indices.values():
            builder.close_through(now)
        for member in self.members:
            state = self.symbols[member.symbol]
            state.builder.close_through(now)
            bars = self.session_bars(member.symbol)
            if not bars:
                excluded[member.symbol] = "no data yet"
            elif bars[-1].ts < stale_before:
                excluded[member.symbol] = "stale quote"
            else:
                work.append(_Work(member, bars, state.baselines, state.oi_now))
        return work, excluded

    def build_minute(
        self, now: datetime, window: SessionWindow | None, *, market_until: datetime | None = None
    ) -> dict[str, Any]:
        """The boards from the bars before `now`'s minute, all on the calling thread."""
        work, excluded = self._collect(now, market_until)
        return self._assemble(now, window, _analyse_all(work), work, excluded)

    async def build_minute_off_loop(
        self, now: datetime, window: SessionWindow | None
    ) -> dict[str, Any]:
        """The same, with the analyses (about a second for the whole universe late in the day) on
        a worker thread so the API keeps answering. They read only the copies `_collect` took."""
        work, excluded = self._collect(now, None)
        analyses = await asyncio.to_thread(_analyse_all, work)
        return self._assemble(now, window, analyses, work, excluded)

    def _assemble(
        self,
        now: datetime,
        window: SessionWindow | None,
        analyses: dict[str, SymbolAnalysis],
        work: list[_Work],
        excluded: dict[str, str],
    ) -> dict[str, Any]:
        cutoff = minute_start(now)
        sectors = {m.symbol: m.sector for m in self.members}
        self.analyses.update(analyses)
        points = [
            overview_point(
                w.member.symbol,
                w.member.sector,
                close=analyses[w.member.symbol].last_price,
                prev_close=w.baselines.prev_close,
                daily_atr=w.baselines.daily_atr,
                direction=analyses[w.member.symbol].result.direction,
                score=analyses[w.member.symbol].result.score,
                rvol=analyses[w.member.symbol].result.rvol,
            )
            for w in work
        ]
        results = {symbol: a.result for symbol, a in analyses.items()}
        stale = sum(1 for reason in excluded.values() if reason == "stale quote")
        partial = bool(self.members) and stale / len(self.members) > PARTIAL_DATA_SHARE
        self.boards = rank_boards(results, excluded=excluded, previous=self.boards)
        self.status.stale = stale
        self.status.partial_data = partial
        self.status.last_minute_at = _iso(now)

        def row(r: BoardRow) -> dict[str, Any]:
            a = analyses[r.symbol]
            return {
                "rank": r.rank,
                "previous_rank": r.previous_rank,
                "symbol": r.symbol,
                "sector": sectors.get(r.symbol),
                "score": r.score,
                "last_price": a.last_price,
                "components": a.result.components,
                "missing": list(a.result.missing),
                "efficiency_ratio": a.result.efficiency_ratio,
                "rvol": a.result.rvol,
            }

        view = sector_view(points)
        snapshot = {
            "as_of": _iso(cutoff),
            "day": self.day.isoformat() if self.day else None,
            "session": None
            if window is None
            else {"kind": window.kind, "name": window.name, "closes": window.closes.isoformat()},
            "disclaimer": DISCLAIMER,
            "universe": len(self.members),
            "stale": stale,
            "partial_data": partial,
            "baselines_ready": self.status.baselines_ready,
            "bullish": [row(r) for r in self.boards.bullish],
            "bearish": [row(r) for r in self.boards.bearish],
            "off_board": self.boards.off_board,
            "overview": {
                "points": [asdict(p) for p in points],
                "breadth": asdict(breadth(points)),
                "sectors": {
                    "rows": [asdict(r) for r in view.rows],
                    "leading": list(view.leading),
                    "lagging": list(view.lagging),
                },
            },
        }
        self.snapshot = snapshot
        return snapshot

    # -- after the close --

    async def close_session(
        self, reader: QuoteReader, day: date, closed_at: datetime, *, recovered: bool = False
    ) -> dict[str, Any]:
        """After the close: the official minute candles replace the sampled bars, the final board
        is built from them (and is what the board shows until the next session), and the session
        is kept for the next sessions' baselines. Returns the final snapshot.

        `recovered`: the process restarted after the close, so the board and the session are
        built from the official candles alone (run_close); both say so."""
        check = BarAgreement()
        for member in self.members:
            state = self.symbols[member.symbol]
            try:
                candles = await reader.get_historical_candles(member.symbol, "minute", day, day)
                official = bars_from_candles(candles, day)
                check = check + agreement(state.builder.bars, official)
                state.official = merge_session(official, state.official)
            except Exception as exc:  # the sampled bars stand where no candle came back
                logger.warning("screener.reconcile_failed", symbol=member.symbol, error=str(exc))
        # Stale against the universe's own last minute, not the clock: a stock that stopped
        # trading before the rest is stale, but a session that ended early for all is not.
        last = [held[-1].ts for m in self.members if (held := self.session_bars(m.symbol))]
        final = self.build_minute(
            closed_at,
            session_at(closed_at - timedelta(seconds=30)),
            market_until=max(last) + timedelta(minutes=1) if last else None,
        )
        final["final"] = True
        if recovered:
            final["recovered"] = True
        # How the in-session bars compared with the official candles, by the feeds that built
        # them (docs/screener-method.md section 2): the evidence on sampling error.
        final["bar_check"] = {"samples": dict(self.samples), **check.summary()}
        logger.info("screener.bar_check", day=day.isoformat(), **final["bar_check"])
        self.store.append_snapshot(day, final)

        bars: dict[str, list[Bar]] = {}
        blocks: dict[str, list[OrderBlock]] = {}
        closing_oi: dict[str, float] = {}
        baselines: dict[str, Baselines] = {}
        for member in self.members:
            state = self.symbols[member.symbol]
            session = self.session_bars(member.symbol)
            if not session:
                continue
            bars[member.symbol] = session
            baselines[member.symbol] = state.baselines
            analysis = analyze(session, state.baselines, oi_now=state.oi_now)
            blocks[member.symbol] = [b for b in analysis.blocks if b.mitigated_at is None]
            if state.oi_now:
                closing_oi[member.symbol] = state.oi_now
        self.store.save_session(
            day,
            bars,
            closing_oi,
            blocks,
            baselines,
            recovered=recovered,
            bar_check=final["bar_check"],
        )
        await self._keep_index_session(reader, day)
        self._closed_day = day
        logger.info("screener.session_kept", day=day.isoformat(), symbols=len(bars))
        return final

    async def _keep_index_session(self, reader: QuoteReader, day: date) -> None:
        """The indices' session: the official minute candles where the broker has them, else the
        sampled bars. Never stops the close."""
        kept: dict[str, list[Bar]] = {}
        for symbol, builder in self.indices.items():
            try:
                candles = await reader.get_historical_candles(symbol, "minute", day, day)
                self.index_official[symbol] = bars_from_candles(candles, day)
            except Exception as exc:  # the sampled bars stand
                logger.warning("screener.index_reconcile_failed", symbol=symbol, error=str(exc))
            builder.close_through(datetime.combine(day, time(23, 59), tzinfo=IST))
            bars = self.index_bars(symbol)
            if bars:
                kept[symbol] = bars
        if kept:
            self.store.save_index_session(day, kept)


_screener: MinuteScreener | None = None


def get_minute_screener() -> MinuteScreener:
    global _screener
    if _screener is None:
        _screener = MinuteScreener()
    return _screener


def reset_minute_screener(screener: MinuteScreener | None = None) -> None:
    """Tests start from a clean service (and their own store)."""
    global _screener
    _screener = screener


# ---- what the jobs ask before doing anything ----


@dataclass(frozen=True, slots=True)
class Readiness:
    state: str
    detail: str
    broker: str | None = None


def _first_broker() -> tuple[str, Any] | None:
    """The broker the Screener reads (the first configured), with its stored credentials."""
    from src.brokers.factory import configured_broker_fingerprint  # the secrets store, lazily

    configured = configured_broker_fingerprint() or ()
    return configured[0] if configured else None


def screener_running() -> bool:
    """Whether the minute Screener runs: switched on itself, or with the orchestrator on, whose live
    day reads its bars (src.orchestrator.sources.LiveScreenerSource). The orchestrator on with the
    Screener off would watch nothing all day (seen 2026-12-14)."""
    settings = get_settings()
    return settings.screener_minute == "on" or settings.orchestrator == "on"


def broker_readiness() -> Readiness:
    """Whether a broker can be read: the Screener never computes without one."""
    from src.brokers.factory import configured_broker_fingerprint  # the secrets store, lazily

    configured = configured_broker_fingerprint() or ()
    if not configured:
        return Readiness(
            "no_broker",
            "No broker connected: connect Zerodha or Upstox in Settings > Brokers. Nothing is "
            "computed without live quotes.",
        )
    broker, credentials = configured[0]
    if credentials.token_status == "never-connected":  # nosec B105 -- a status label, not a secret
        return Readiness(
            "no_broker",
            f"{broker} has an API key but has never been connected: log in from Settings > "
            "Brokers. Nothing is computed without live quotes.",
            broker,
        )
    if credentials.token_status != "valid":  # nosec B105 -- a status label, not a secret
        return Readiness(
            "token_expired",
            f"The {broker} session has expired (brokers end it each morning around 06:00 IST): "
            "reconnect in Settings > Brokers. Nothing is computed until then.",
            broker,
        )
    return Readiness("ready", "", broker)


async def run_sweep(
    session_factory: async_sessionmaker[AsyncSession],
    reader_factory: Any,
    *,
    screener: MinuteScreener | None = None,
    now: datetime | None = None,
) -> None:
    """The 5-second job. Does nothing outside a session or while switched off (and the stream,
    if one is open, is closed)."""
    screener = screener or get_minute_screener()
    now = now or datetime.now(UTC)
    if not screener_running():
        await screener.stop_stream()
        screener.status.state, screener.status.detail = "off", ScreenerStatus().detail
        return
    window = session_at(now)
    if window is None:
        await screener.stop_stream()
        await screener.warm_history(now)
        return
    ready = broker_readiness()
    screener.status.broker = ready.broker
    if ready.state != "ready":
        await screener.stop_stream()
        screener.status.state, screener.status.detail = ready.state, ready.detail
        return
    reader = reader_factory()
    if reader is None:
        await screener.stop_stream()
        screener.status.state = "no_broker"
        return
    day = now.astimezone(IST).date()
    if screener.day != day:
        async with screener._prepare_lock:
            if screener.day != day:
                screener.status.state, screener.status.detail = (
                    "preparing",
                    "Loading the F&O list and its futures for today.",
                )
                async with session_factory() as db:
                    members = await screener.load_universe(db, reader, day)
                if not members:
                    screener.status.state, screener.status.detail = (
                        "idle",
                        "The F&O list is not loaded (Settings > F&O stocks).",
                    )
                    return
                history = await asyncio.to_thread(screener.store.digests_before, day)
                screener.start_day(day, members, history)
                screener._baseline_task = asyncio.create_task(
                    screener.prepare_history(reader, day, now)
                )
    screener.status.session = window.name or window.kind
    screener.status.state, screener.status.detail = "running", ""
    if await screener.ensure_feed(reader, now):
        await screener.sweep(reader, now)
    else:
        await screener.read_futures_oi(reader, now)


REDIS_LATEST_KEY = "screener:latest"


async def publish_snapshot(redis: Any, snapshot: dict[str, Any]) -> None:
    try:
        await redis.set(REDIS_LATEST_KEY, json.dumps(snapshot))
    except Exception as exc:  # the API falls back to the lake's last snapshot
        logger.warning("screener.redis_unavailable", error=str(exc))


async def run_minute(
    redis: Any,
    *,
    screener: MinuteScreener | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """The once-a-minute job: the boards from the bars so far."""
    screener = screener or get_minute_screener()
    now = now or datetime.now(UTC)
    if screener.status.state != "running" or screener.day is None:
        return None
    window = session_at(now - timedelta(seconds=30))  # the minute just closed
    snapshot = await screener.build_minute_off_loop(now, window)
    screener.store.append_snapshot(screener.day, snapshot)
    await publish_snapshot(redis, snapshot)
    return snapshot


async def run_close(
    redis: Any,
    reader_factory: Any,
    *,
    screener: MinuteScreener | None = None,
    now: datetime | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> dict[str, Any] | None:
    """After the day's last session: reconcile, publish the final board and keep the session,
    once. If this process never screened today (it restarted after the close), the day is
    recovered from the official candles instead (`recover_close`)."""
    screener = screener or get_minute_screener()
    now = now or datetime.now(UTC)
    day = screener.day
    if day is None or screener._closed_day == day:
        if session_factory is None or day == now.astimezone(IST).date():
            return None
        return await recover_close(redis, reader_factory, session_factory, screener, now)
    windows = sessions_on(day)
    if not windows:
        return None
    closed_at = datetime.combine(day, windows[-1].closes, tzinfo=IST)
    if now < closed_at:
        return None
    await screener.stop_stream()
    reader = reader_factory()
    if reader is None:
        return None
    final = await screener.close_session(reader, day, closed_at)
    await publish_snapshot(redis, final)
    screener.status.state, screener.status.detail = "closed", closed_detail(day)
    return final


async def recover_close(
    redis: Any,
    reader_factory: Any,
    session_factory: async_sessionmaker[AsyncSession],
    screener: MinuteScreener,
    now: datetime,
) -> dict[str, Any] | None:
    """The process restarted after today's close, so today's final board was never built and the
    session never kept: the next sessions' baselines would miss it, and so would the hand-off.
    With the switch on and a usable broker, the day is set up again (universe, daily baselines,
    closing futures OI from one quote call) and closed from the official candles alone. Marked
    `recovered`. Only today, and only once: a kept session file means there is nothing to do."""
    if not screener_running():
        return None
    day = now.astimezone(IST).date()
    windows = sessions_on(day)
    if not windows or screener.store.has_session(day):
        return None
    closed_at = datetime.combine(day, windows[-1].closes, tzinfo=IST)
    if now < closed_at or broker_readiness().state != "ready":
        return None
    reader = reader_factory()
    if reader is None:
        return None
    async with session_factory() as db:
        members = await screener.load_universe(db, reader, day)
    if not members:
        return None
    history = await asyncio.to_thread(screener.store.digests_before, day)
    screener.start_day(day, members, history)
    failed = await screener.load_daily_baselines(reader, day, now)
    await screener.retry_daily_baselines(reader, day, now, failed)
    quotes = await reader.get_quotes(screener.instruments(), batch_size=MAX_QUOTE_BATCH_SIZE)
    for member in members:
        screener.symbols[member.symbol].oi_now = futures_oi(member, quotes)
    final = await screener.close_session(reader, day, closed_at, recovered=True)
    await publish_snapshot(redis, final)
    screener.status.state, screener.status.detail = "closed", closed_detail(day)
    logger.info("screener.close_recovered", day=day.isoformat(), symbols=len(members))
    return final


def closed_detail(day: date | None) -> str:
    if day is None:
        return "Market closed. No session has been screened yet: the board fills in the session."
    return f"Market closed: the board shows the final snapshot of {day.isoformat()}."


# ---- what the API reads ----


def current_status(
    screener: MinuteScreener | None = None, now: datetime | None = None
) -> ScreenerStatus:
    """The service's own status, with the switch, the clock and the broker checked now: the jobs
    only update it when they run, and the API must not say "running" after the close."""
    screener = screener or get_minute_screener()
    now = now or datetime.now(UTC)
    status = ScreenerStatus(**asdict(screener.status))
    if not screener_running():
        status.state, status.detail = "off", ScreenerStatus().detail
        return status
    window = session_at(now)
    if window is None:
        last = screener.day or _last_screened_day(screener)
        status.state, status.detail, status.session = "closed", closed_detail(last), None
        return status
    ready = broker_readiness()
    status.broker = ready.broker
    if ready.state != "ready":
        status.state, status.detail = ready.state, ready.detail
    elif status.state not in ("running", "preparing", "idle"):
        status.state, status.detail = "starting", "Waiting for the first sweep (every 5 seconds)."
    status.session = window.name or window.kind
    return status


def _last_screened_day(screener: MinuteScreener) -> date | None:
    last = screener.store.last_snapshot()
    return date.fromisoformat(last["day"]) if last and last.get("day") else None


async def latest_snapshot(
    redis: Any, screener: MinuteScreener | None = None
) -> dict[str, Any] | None:
    """The newest board: this process's own, else Redis's (another worker's), else the last line
    of the newest snapshot file (after a restart). None when nothing was ever screened."""
    screener = screener or get_minute_screener()
    if screener.snapshot is not None:
        return screener.snapshot
    try:
        raw = await redis.get(REDIS_LATEST_KEY)
    except Exception as exc:
        logger.warning("screener.redis_unavailable", error=str(exc))
        raw = None
    if raw:
        parsed: dict[str, Any] = json.loads(raw)
        return parsed
    return screener.store.last_snapshot()


def _bar_ts(bars: Sequence[Bar], index: int | None) -> str | None:
    if index is None or not 0 <= index < len(bars):
        return None
    return _iso(bars[index].ts)


def describe(symbol: str, bars: Sequence[Bar], analysis: SymbolAnalysis) -> dict[str, Any]:
    """One stock's detectors, levels and score, with bar indices turned into times. A block
    carried from the previous session has no time today (`prior_session`)."""
    result = analysis.result
    return {
        "symbol": symbol,
        "as_of": _iso(bars[-1].ts),
        "last_price": analysis.last_price,
        "vwap": analysis.vwap,
        "atr_1m": analysis.atr_1m,
        "score": {
            "state": result.state,
            "score": result.score,
            "direction": result.direction,
            "reason": result.reason,
            "components": result.components,
            "missing": list(result.missing),
            "efficiency_ratio": result.efficiency_ratio,
            "rvol": result.rvol,
        },
        "bars": [_bar_row(b) for b in bars],
        "order_blocks": [
            {
                "direction": b.direction,
                "status": b.status,
                "top": b.top,
                "bottom": b.bottom,
                "event_kind": b.event_kind,
                "has_fvg": b.has_fvg,
                "prior_session": b.prior_session,
                "formed_at": None if b.prior_session else _bar_ts(bars, b.formed_at),
                "candle_at": None if b.prior_session else _bar_ts(bars, b.candle_index),
                "tested_at": _bar_ts(bars, b.tested_at),
                "mitigated_at": _bar_ts(bars, b.mitigated_at),
            }
            for b in analysis.blocks
        ],
        "structure": [
            {
                "kind": e.kind,
                "direction": e.direction,
                "at": _bar_ts(bars, e.index),
                "level": e.swing.price,
            }
            for e in analysis.events
        ],
        "liquidity": [
            {
                "kind": level.kind,
                "side": level.side,
                "level": level.level,
                "bottom": level.bottom,
                "top": level.top,
                "status": level.status,
                "known_at": _bar_ts(bars, level.known_at),  # None: known before the open
                "event_at": _bar_ts(bars, level.event_at),
            }
            for level in analysis.liquidity
        ],
        "support": [asdict(level) for level in analysis.levels.support],
        "resistance": [asdict(level) for level in analysis.levels.resistance],
    }


def symbol_detail(
    symbol: str, screener: MinuteScreener | None = None
) -> tuple[dict[str, Any] | None, str]:
    """(detail, where it came from): today's session while one is screened, else the last kept
    session analysed exactly as at its close. (None, why) when there is nothing to show."""
    screener = screener or get_minute_screener()
    state = screener.symbols.get(symbol)
    if state is not None:
        bars = screener.session_bars(symbol)
        if bars:
            analysis = analyze(bars, state.baselines, oi_now=state.oi_now)
            return describe(symbol, bars, analysis), "live"
    stored = screener.store.last_session()
    if stored is None or symbol not in stored.get("bars", {}):
        return None, "No bars for this stock yet: it fills in once a session has been screened."
    bars = [_row_bar(r) for r in stored["bars"][symbol]]
    if not bars:
        return None, "No bars for this stock in the last screened session."
    baselines = _row_baselines(stored.get("baselines", {}).get(symbol, {}))
    oi = stored.get("closing_oi", {}).get(symbol)
    return describe(symbol, bars, analyze(bars, baselines, oi_now=oi)), stored["day"]
