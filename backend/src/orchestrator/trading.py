"""The trade pipeline: a playbook's signal, step by step, to a paper trade, and that trade to
its exit.

In day-trader-skill's order, each step written to the decision log with its agent and reason:

1. the signal (src.orchestrator.playbooks): a match, not a buy;
2. the exit plan (src.engine.daytrade.exit_plan): the playbook's stop, a target at the operator's
   R, out by 15:10, all on the underlying;
3. the instrument (src.orchestrator.instruments, Phase 4): the stock itself, its future, or an
   option structure on the setup's direction, of which one lot must fit the operator's limits; an
   index can be traded with whatever fits, the future first and then an option; a past day's
   futures and options are modelled from NSE's closes of the session before and say so;
4. the odds (src.engine.daytrade.timemachine): the rest of the day replayed from the underlying's
   own last sessions; a trade leaning toward its stop by more than the operator allows is skipped;
5. the size: the most the trade may lose, costs included, decides it; futures and options come in
   whole lots, and an option structure is sized on everything it can lose (its premium, or its
   spread less the credit), but a bought index option on what it loses at the stop;
6. the day-trading risk budget (src.engine.daytrade.risk_budget): the day's loss, trades, entry
   window, shorts, and NSE's F&O ban list and results days;
7. on a real day, the risk gate (src.orchestration.risk_gate): the kill switch first, then
   compliance and, for options, the naked-options scan; a replay has no kill switch to consult;
8. the paper fill, with India's trading costs for the segment (src.engine.backtest.friction).

Each minute an open trade is checked against its stop and target on the underlying's minute bar
(a bar that touches both counts as the stop), and closed at the flat-by time otherwise; the
instrument is valued at that price, or on a real day a bought index option at what buyers bid for
it. An exit is never held back by a day limit; on a real day it
still passes the risk gate, so a tripped kill switch holds it (Phase 6's rule), and the decision
log says so until it can go.

One trade per underlying per day. In live mode (Phase 7) step 8 is a ticket instead of a paper
fill (src.orchestrator.live): an entry waits for a person's yes that names it, unless live autonomy
is on, and the trade opens only when the broker confirms the fill, at the broker's price; its exits
go as tickets too, at once, and close it at the broker's price. Live trades stocks only.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.engine.backtest.friction import compute_leg_costs
from src.engine.daytrade import budget, exit_plan, risk_budget, timemachine
from src.engine.daytrade import derivatives as dv
from src.engine.daytrade.market import NSE, NSE_FLAT_BY, Bar, aggregate, clock12
from src.engine.risk import live_exit
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import instruments as ins
from src.orchestrator.house_limit import largest_position_pct, regulatory_provider
from src.orchestrator.playbooks import LABELS, Signal
from src.orchestrator.sources import HISTORY_SESSIONS, IST

if TYPE_CHECKING:
    from src.orchestrator.loop import Decision
    from src.orchestrator.states import StateAt

logger = structlog.get_logger(__name__)

TICK = 0.05  # NSE's tick for most equities; the instrument list carries each one's own
REPLAYS = 4_000
SIGNAL_AGENT = {
    "orb": "market-analyst",
    "ob_retest": "screener-agent",
    "sweep_reversal": "screener-agent",
}
LIST_NAMES = {"fno_ban": "F&O ban list", "results": "results calendar"}
QUOTE_SECONDS = 10.0  # the longest an exit or a mark waits for a contract's own quote
QUOTE_FRESH = timedelta(minutes=3)  # a bid read later than this is not the price of that exit


def _rs(x: float) -> str:
    return f"₹{x:,.2f}"


def _rs0(x: float) -> str:
    return f"{'-' if x < 0 else ''}₹{abs(x):,.0f}"


@dataclass(frozen=True)
class Limits:
    """The operator's values for the playbooks (Settings > Trading desk), with a replay's own
    what-if values over them."""

    capital: float
    max_loss_per_trade: float
    max_daily_loss: float
    max_trades_per_day: int
    target_r: float
    min_edge: float
    allow_short: bool
    instrument: str
    option_structure: str
    max_iv: float
    max_position_pct: float
    futures_margin_pct: float
    min_days_to_expiry: int
    rate: float
    stop_buffer_atr: float = 0.1
    min_expected_r: float | None = None  # the cost guards: None is not checked
    max_cost_r: float | None = None
    index_instrument: str = "skip"
    min_stop_pct: float | None = None  # the research's levers: None / "none" is today's way
    skip_playbook: str = "none"
    option_gap_pct: float = 0.0  # what crossing an option's bid-ask gap costs, % of its price
    index_gap_pct: float = 0.0  # the same for NIFTY's and BANKNIFTY's options, traded far more
    index_min_expected_r: float | None = None  # an index setup's own; None is the one above
    max_option_cost: float | None = None  # the most a bought index option may cost

    @property
    def money(self) -> ins.Money:
        return ins.Money(
            self.capital, self.max_loss_per_trade, self.max_position_pct, self.max_option_cost
        )

    def least_r(self, symbol: str) -> tuple[float | None, str]:
        """(the least average R after costs a setup in `symbol` must show, the setting it is)."""
        if symbol in dv.INDICES and self.index_min_expected_r is not None:
            return self.index_min_expected_r, "index_min_expected_r"
        return self.min_expected_r, "min_expected_r"

    def gap_for(self, symbol: str) -> float:
        return self.index_gap_pct if symbol in dv.INDICES else self.option_gap_pct

    @classmethod
    def resolve(cls, overrides: Mapping[str, Any] | None = None) -> Limits:
        s = get_settings()
        values: dict[str, Any] = {
            "capital": s.orchestrator_capital,
            "max_loss_per_trade": s.orchestrator_max_loss_per_trade,
            "max_daily_loss": s.orchestrator_max_daily_loss,
            "max_trades_per_day": s.orchestrator_max_trades_per_day,
            "target_r": s.orchestrator_target_r,
            "min_edge": s.orchestrator_min_edge,
            "allow_short": s.orchestrator_allow_short == "on",
            "instrument": s.orchestrator_instrument,
            "option_structure": s.orchestrator_option_structure,
            "max_iv": s.orchestrator_max_iv,
            "max_position_pct": largest_position_pct(),
            "futures_margin_pct": s.orchestrator_futures_margin_pct,
            "min_days_to_expiry": s.paper_options_min_days_to_expiry,
            "rate": s.risk_free_rate,
            "stop_buffer_atr": s.orchestrator_stop_buffer_atr,
            "min_expected_r": s.orchestrator_min_expected_r,
            "max_cost_r": s.orchestrator_max_cost_r,
            "index_instrument": s.orchestrator_index_instrument,
            "min_stop_pct": s.orchestrator_min_stop_pct,
            "skip_playbook": s.orchestrator_skip_playbook,
            "option_gap_pct": s.orchestrator_option_slippage_pct,
            "index_gap_pct": s.orchestrator_index_option_slippage_pct,
            "index_min_expected_r": s.orchestrator_index_min_expected_r,
            "max_option_cost": s.orchestrator_max_option_cost,
        }
        names = {f.name for f in fields(cls)}
        values.update({k: v for k, v in (overrides or {}).items() if k in names and v is not None})
        return cls(**values)


@dataclass
class Open:
    id: uuid.UUID
    symbol: str
    playbook: str
    side: str
    quantity: int
    entry: float  # the underlying's
    stop: float
    target: float
    flat_by: time
    max_loss: float
    entry_costs: float
    checked_through: datetime  # bars that started before this were checked already
    position: ins.Position = field(default_factory=lambda: ins.equity(""))
    entry_value: float = 0.0  # the instrument's, a unit
    capital: float = 0.0  # cash or margin it ties up
    moved: set[str] = field(default_factory=set)  # the move alerts rung: "up", "down"
    # live: the exit and the stop the broker holds for it (their tickets), what has already been
    # closed (shares, price), whether a stop still has to be placed and when that was last tried,
    # and since when the price has been at the stop
    exiting: uuid.UUID | None = None
    resting: uuid.UUID | None = None
    closed: list[tuple[int, float]] = field(default_factory=list)
    needs_stop: bool = False
    stop_asked: datetime | None = None
    stop_reached: datetime | None = None

    @property
    def held(self) -> int:
        """The shares still held: all of them but for what a stop or an exit filled in part."""
        return live_exit.still_held(self.quantity, (q for q, _ in self.closed))

    @property
    def sign(self) -> int:
        return self.position.side_sign(self.side)

    @property
    def order_symbol(self) -> str:
        return self.symbol if self.position.kind == "equity" else self.position.contract


@dataclass
class Book:
    """The day's trading state, mirrored from the rows it writes."""

    day: date
    open: dict[str, Open] = field(default_factory=dict)
    taken: set[str] = field(default_factory=set)  # underlyings traded today: one a day each
    seen: set[tuple[str, str]] = field(default_factory=set)  # (underlying, playbook) weighed
    placed: list[risk_budget.PlacedToday] = field(default_factory=list)
    realized_net: float = 0.0
    trades: int = 0
    wins: int = 0
    history: dict[str, list[Bar]] = field(default_factory=dict)
    lists: dict[str, frozenset[str] | None] = field(default_factory=dict)
    lots: dict[str, int] = field(default_factory=dict)
    held_said: set[str] = field(default_factory=set)
    tickets: dict[uuid.UUID, str] = field(
        default_factory=dict
    )  # live: each ticket's status, as said


def ticket_said(ticket: Any) -> tuple[str, str]:
    """A live ticket's verdict and sentence for the decision log."""
    status, words = ticket.status, ticket.words
    if status == "waiting":
        until = ticket.expires_at.astimezone(IST) if ticket.expires_at else None
        by = f" by {clock12(until.time())} IST" if until else ""
        return "waiting", (
            f"Waiting for your yes: {words} To send it, type “{ticket.phrase}” on the Today "
            f"screen{by}."
        )
    if status == "submitted":
        how = "on live autonomy" if ticket.autonomous else f"approved by {ticket.decided_by}"
        return "submitted", f"Sent to {ticket.broker_name} ({how}): {words}"
    if status == "dry_run":
        quote = f" at a quote of ₹{ticket.quote_price:,.2f}" if ticket.quote_price else ""
        return "dry_run", (
            f"Dry run, not sent: every check before the broker passed{quote}. {words}"
        )
    if status == "declined":
        return "declined", f"Declined by {ticket.decided_by}, not sent: {words}"
    if status == "expired":
        return "expired", f"Expired, not sent: nobody approved it in time. {words}"
    if status in ("failed", "rejected", "cancelled"):
        return status, f"Not done: {ticket.reason}. {words}"
    if status == "unknown":
        return "unknown", (
            f"No answer yet, so it may be at the broker: {ticket.reason}. Its order book is read "
            f"until that is known, and nothing is sent again meanwhile. {words}"
        )
    return status, words


def levels_of(plan: exit_plan.ExitPlan, at: datetime) -> ins.Levels:
    return ins.Levels(plan.entry, plan.stop, plan.target, at, NSE_FLAT_BY)


def bar_exit(
    bar: Bar, side: str, stop: float, target: float, flat_at: datetime
) -> tuple[float, str] | None:
    """(the price, the reason) a trade ends on in this minute, or None while it goes on. A minute
    that touches both the stop and the target counts as the stop, and one that opens past either
    ends at its open: the price a real order would have got."""
    long = side == "buy"
    if (bar.low <= stop) if long else (bar.high >= stop):
        gap = bar.open < stop if long else bar.open > stop
        return (bar.open if gap else stop), "stop"
    if (bar.high >= target) if long else (bar.low <= target):
        gap = bar.open > target if long else bar.open < target
        return (bar.open if gap else target), "target"
    if bar.start + timedelta(minutes=1) >= flat_at:
        return bar.close, "flat_by"
    return None


def _tick(value: float) -> float:
    return round(round(value / TICK) * TICK, 2)


def round_trip_costs(price: float, quantity: int, side: str) -> float:
    """India's intraday charges for opening and closing `quantity` at `price` (src.engine.backtest.
    friction: brokerage, STT, exchange charges, SEBI fee, stamp duty, GST)."""
    turnover = price * quantity
    entry = compute_leg_costs(turnover=turnover, is_buy=side == "buy", is_delivery=False)
    exit_ = compute_leg_costs(turnover=turnover, is_buy=side != "buy", is_delivery=False)
    return entry.total + exit_.total


def widened_stop(
    price: float, side: str, stop: float, min_stop_pct: float | None
) -> tuple[float, str | None]:
    """(the stop to plan with, words when it was widened). A stop closer to `price` than
    `min_stop_pct` % of it moves out to that distance, on the same side; otherwise it stays."""
    if not min_stop_pct or price <= 0:
        return stop, None
    least = price * min_stop_pct / 100
    if abs(price - stop) >= least:
        return stop, None
    wider = price - least if side == "buy" else price + least
    return wider, f"widened from {_rs(stop)} to the least {min_stop_pct:g}% distance"


def entry_slot(at: datetime) -> int:
    """The last complete 5-minute bar at `at`: the Time Machine's entry bar."""
    minutes = (at.hour * 60 + at.minute) - (NSE.opens.hour * 60 + NSE.opens.minute)
    return max(0, minutes // NSE.bar_minutes - 1)


def daily_returns(bars: Sequence[Bar]) -> Any:
    """Each session's close-to-close return, by day: what the correlation constraint compares."""
    import pandas as pd

    last: dict[date, float] = {}
    for b in sorted(bars, key=lambda x: x.start):
        last[b.start.date()] = b.close
    closes = pd.Series([last[d] for d in sorted(last)], index=pd.to_datetime(sorted(last)))
    return closes.pct_change().dropna()


@dataclass(frozen=True)
class SeriesBenchmark:
    """NIFTY's daily returns from its own kept sessions (src.engine.risk.correlation_constraint's
    benchmark provider)."""

    returns: Any

    def daily_returns(self) -> Any:
        return self.returns


def daily_closes(bars: Sequence[Bar]) -> list[float]:
    """Each session's last close, oldest first."""
    last: dict[date, float] = {}
    for b in sorted(bars, key=lambda x: x.start):
        last[b.start.date()] = b.close
    return [last[d] for d in sorted(last)]


async def past_sessions(source: Any, day: date, symbols: Sequence[str]) -> dict[str, list[Bar]]:
    """Each symbol's five-minute bars in the sessions before `day`: what its odds are worked out
    on. Read off the event loop: the session files are large."""

    def read() -> dict[str, list[Bar]]:
        raw = source.history(day, list(symbols), HISTORY_SESSIONS)
        return {s: aggregate(bars, NSE) for s, bars in raw.items()}

    return await asyncio.to_thread(read)


class Trader:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        mode: str,
        run_id: uuid.UUID | None,
        overrides: Mapping[str, Any] | None = None,
        reader: ins.DerivativesReader | None = None,
        persist: bool = True,
        replays: int = REPLAYS,
        odds_seen: dict[timemachine.TradePlan, dict[str, Any]] | None = None,
    ) -> None:
        """`persist` False: the trades are kept in `records`, never written (the research's
        what-if days). `replays`: the Time Machine's, fewer for a study. `odds_seen`: a study's
        simulations so far, so a plan two variants share is simulated once (same seed, same
        numbers)."""
        self.session_factory = session_factory
        self.persist = persist
        self.replays = replays
        self.odds_seen = odds_seen
        self.records: dict[uuid.UUID, dict[str, Any]] = {}
        self.mode = mode
        self.run_id = run_id
        self.overrides = dict(overrides or {})
        self.reader = reader
        # A reader handed in (a test's, the research's) is kept; one built here is rebuilt once
        # the stored broker credentials change, so a morning's new login replaces yesterday's
        # expired token instead of the desk asking the broker with it all day.
        self._reader_given = reader is not None
        self._reader_fingerprint: Any = None
        self.book: Book | None = None
        self._history_source: Any = None
        self._history_tried: dict[str, datetime] = {}
        from src.orchestrator import live

        self.adapter_factory: live.AdapterFactory = live.default_adapter  # live mode's broker

    # ---- the day

    def start_day(
        self,
        day: date,
        lists: dict[str, frozenset[str] | None],
        lots: Mapping[str, int] | None = None,
    ) -> None:
        self.book = Book(day=day, lists=lists, lots=dict(lots or {}))
        self._history_tried = {}

    async def load_history(
        self, source: Any, symbols: Sequence[str], held: Mapping[str, list[Bar]] | None = None
    ) -> None:
        """The past sessions of `symbols`. `held`: those read when the stocks were chosen."""
        assert self.book is not None
        self._history_source = source
        history = {s: held[s] for s in symbols if s in held} if held else {}
        if missing := [s for s in symbols if s not in history]:
            history |= await past_sessions(source, self.book.day, missing)
        self.book.history = history

    def use_history(self, history: Mapping[str, list[Bar]]) -> None:
        """The same, already read: a study plays one day many times, and reading a day's 30 past
        sessions again for each was nearly all of its time (measured 2026-12-26)."""
        assert self.book is not None
        self._history_source = None  # nothing more arrives for a past day
        self.book.history = dict(history)

    async def _history_for(self, symbol: str, now: datetime) -> list[Bar]:
        """A stock's past sessions, read again when there are too few: on a live day the
        Screener backfills them in the background, after the day's history was first read (seen
        2026-12-14: every setup "only 0 full sessions" until a restart). At most every 5 minutes."""
        book = self.book
        assert book is not None
        bars = book.history.get(symbol, [])
        days = {b.start.date() for b in bars}
        last = self._history_tried.get(symbol)
        if (
            len(days) < timemachine.MIN_SESSIONS
            and self._history_source is not None
            and (last is None or now - last >= timedelta(minutes=5))
        ):
            self._history_tried[symbol] = now
            raw = await asyncio.to_thread(
                self._history_source.history, book.day, [symbol], HISTORY_SESSIONS
            )
            bars = aggregate(raw.get(symbol, []), NSE)
            book.history[symbol] = bars
        return bars

    async def _nifty_history(self) -> list[Bar]:
        """NIFTY's past sessions, for the correlation constraint: read once a day."""
        book = self.book
        assert book is not None
        if "NIFTY" not in book.history and self._history_source is not None:
            raw = await asyncio.to_thread(
                self._history_source.history, book.day, ["NIFTY"], HISTORY_SESSIONS
            )
            book.history["NIFTY"] = aggregate(raw.get("NIFTY", []), NSE)
        return book.history.get("NIFTY", [])

    @property
    def broker_path(self) -> bool:
        """Live mode, or a dry run of it: orders become tickets for the broker (a dry run's are
        checked in full and never sent)."""
        return self.mode in ("live", "dry_run")

    def _db(self) -> Any:
        """A session, or (not persisting) one that keeps nothing."""
        return self.session_factory() if self.persist else _NoSession()

    async def resume(self) -> int:
        """After a restart: the day's open paper trades back into the book, so they are managed and
        closed as before. Returns how many."""
        book = self.book
        if book is None or self.mode == "replay":
            return 0
        async with self.session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(OrchestratorTrade).where(
                            OrchestratorTrade.day == book.day,
                            OrchestratorTrade.mode == self.mode,
                        )
                    )
                )
                .scalars()
                .all()
            )
        resumed = 0
        for row in rows:
            book.taken.add(row.symbol)
            book.placed.append(
                risk_budget.PlacedToday(row.symbol, row.side, "entry", row.details.get("max_loss"))  # type: ignore[arg-type]
            )
            if row.status != "open":
                book.trades += 1
                book.realized_net += row.net_pnl or 0.0
                book.wins += int((row.net_pnl or 0.0) > 0)
                continue
            position = position_from(row)
            entry_at = row.entry_at.astimezone(IST).replace(tzinfo=None)
            mark_at = (row.mark_at or row.entry_at).astimezone(IST).replace(tzinfo=None)
            book.open[row.symbol] = Open(
                row.id, row.symbol, row.playbook, row.side, row.quantity, row.entry_price,
                row.stop, row.target, time.fromisoformat(row.flat_by),
                float(row.details.get("max_loss") or 0.0), row.costs,
                checked_through=max(entry_at, mark_at), position=position,
                entry_value=row.entry_value if row.entry_value is not None else row.entry_price,
                capital=float(row.details.get("capital") or 0.0),
            )  # fmt: skip
            resumed += 1
        if self.broker_path:
            await self._resume_tickets()
        return resumed

    async def _resume_tickets(self) -> None:
        """Live: the day's tickets as already said, their underlyings taken, and each open trade
        with what the broker holds for it. An entry that filled just before the app stopped, with no
        trade yet, is left unsaid: the next look opens it."""
        from src.orchestrator import live

        book = self.book
        assert book is not None
        tickets = await live.tickets_for(self.session_factory, book.day)
        for trade in book.open.values():
            self._at_broker(trade, tickets)
        for t in tickets:
            if t.kind != "entry" or t.status != "filled" or t.trade_id is not None:
                book.tickets[t.id] = t.status
            if t.kind == "entry" and t.symbol not in book.taken:
                book.taken.add(t.symbol)
                book.placed.append(
                    risk_budget.PlacedToday(
                        t.symbol,
                        "buy" if t.side == "buy" else "sell",
                        "entry",
                        t.plan.get("max_loss"),
                    )  # fmt: skip
                )

    def _derivatives_reader(self) -> ins.DerivativesReader | None:
        if self._reader_given:
            return self.reader
        from src.brokers.factory import build_configured_adapter, configured_broker_fingerprint

        fingerprint = configured_broker_fingerprint()
        if self.reader is None or fingerprint != self._reader_fingerprint:
            self._reader_fingerprint = fingerprint
            self.reader = build_configured_adapter() if fingerprint else None
        return self.reader

    async def _position(
        self, signal: Signal, lim: Limits, plan: exit_plan.ExitPlan, at: datetime
    ) -> ins.Position:
        """What the setup is traded with: the first of its kinds whose one lot fits."""
        kinds: tuple[ins.Kind, ...] = (ins.KINDS[lim.instrument],)
        symbol = signal.symbol
        if kinds == ("equity",):
            if symbol not in dv.INDICES:
                return ins.equity(symbol)
            if lim.index_instrument == "skip":
                raise ins.Unavailable(
                    f"{symbol} is an index and cannot be bought for cash: Settings > Trading desk "
                    "leaves its setups out"
                )
            if self.broker_path:
                raise ins.Unavailable(
                    f"{symbol} is an index: its setups trade as futures or options on paper only, "
                    "and live trades stocks only"
                )
            kinds = ins.INDEX_KINDS[lim.index_instrument]  # an index setup, with cash
        whys: list[str] = []
        for kind in kinds:
            try:
                return await self._derivative(signal, lim, plan, at, kind)
            except ins.Unavailable as exc:
                if str(exc) not in whys:
                    whys.append(str(exc))
        raise ins.Unavailable("; and ".join(whys))

    async def _derivative(
        self, signal: Signal, lim: Limits, plan: exit_plan.ExitPlan, at: datetime, kind: ins.Kind
    ) -> ins.Position:
        """The setup's future, or its option trade."""
        book = self.book
        assert book is not None
        symbol, spot = signal.symbol, plan.entry
        direction: dv.Direction = "up" if signal.side == "buy" else "down"
        realised = dv.realised_vol(daily_closes(book.history.get(symbol, []))[-31:])
        asked: dict[str, Any] = {
            "structure": lim.option_structure, "max_iv": lim.max_iv,
            "min_days": lim.min_days_to_expiry, "rate": lim.rate, "money": lim.money,
            "gap_pct": lim.gap_for(symbol), "levels": levels_of(plan, at),
        }  # fmt: skip
        if self.mode == "replay":
            try:
                return await self._past_position(symbol, kind, direction, spot, at, realised, asked)
            except dv.DerivativeError as exc:
                raise ins.Unavailable(str(exc)) from exc
        reader = self._derivatives_reader()
        if reader is None:
            raise ins.Unavailable("no broker is connected to price the future or the options")
        try:
            if kind == "future":
                return await ins.live_future(
                    reader, symbol, spot, book.day, lim.min_days_to_expiry, lim.money
                )
            return await ins.live_option(reader, symbol, direction, spot, at, realised, **asked)
        except ins.Unavailable:
            raise
        except Exception as exc:  # a broker error costs the trade, never the loop
            raise ins.Unavailable(f"the broker could not price it: {exc}") from exc

    async def _past_position(
        self,
        symbol: str,
        kind: ins.Kind,
        direction: dv.Direction,
        spot: float,
        at: datetime,
        realised: float | None,
        asked: dict[str, Any],
    ) -> ins.Position:
        """A replayed day's future or option trade: from NSE's closes of the session before it,
        or modelled when none are kept (src.orchestrator.instruments)."""
        from src.data import fo_prices
        from src.data.nse_calendar import is_nse_trading_day

        book = self.book
        assert book is not None
        lake = Path(get_settings().data_lake_path)
        closes = await asyncio.to_thread(fo_prices.before, lake, book.day)
        listed = closes.underlyings.get(symbol) if closes else None
        min_days, money = asked["min_days"], asked["money"]
        if closes is not None and listed is not None:
            if kind == "future":
                return ins.market_future(listed, closes.day, spot, book.day, min_days, money)
            return ins.market_option(listed, closes.day, direction, spot, at, realised, **asked)
        lot = book.lots.get(symbol)
        if not lot:
            raise ins.Unavailable(f"no lot size is known for {symbol} (Settings > F&O stocks)")
        if kind == "future":
            return ins.model_future(
                symbol, lot, spot, book.day, min_days, is_nse_trading_day, money
            )
        return ins.model_option(
            symbol, direction, spot, at, lot, realised, is_trading_day=is_nse_trading_day, **asked
        )

    # ---- a signal, step by step

    async def consider(self, signal: Signal, today: Sequence[Bar], st: StateAt) -> list[Decision]:
        from src.orchestrator.loop import Decision

        book = self.book
        assert book is not None
        key = (signal.symbol, signal.playbook)
        if signal.symbol in book.taken or signal.symbol in book.open or key in book.seen:
            return []  # one trade an underlying a day; each playbook weighs it once a day
        book.seen.add(key)
        lim = Limits.resolve(self.overrides)
        out: list[Decision] = []
        label = LABELS[signal.playbook]
        now = signal.at

        def say(step: str, verdict: str, reason: str, agent: str, /, **details: Any) -> None:
            out.append(
                Decision(
                    now,
                    st.state,
                    step,
                    verdict,
                    reason,
                    agent=agent,
                    symbol=signal.symbol,
                    playbook=signal.playbook,
                    details=details,
                )
            )

        say(
            "signal",
            "seen",
            f"{signal.reason} A {label}: a match, not yet a trade.",
            SIGNAL_AGENT[signal.playbook],
            side=signal.side,
            price=signal.price,
            **signal.details,
        )

        if signal.playbook == lim.skip_playbook:
            say(
                "signal",
                "skipped",
                f"Not traded: the {label} is the playbook left out (Settings > Trading desk).",
                SIGNAL_AGENT[signal.playbook],
            )
            return out

        # 2. the exit plan, on the underlying; a stop closer than the least distance is widened
        stop, stop_label = widened_stop(signal.price, signal.side, signal.stop, lim.min_stop_pct)
        stop_label = stop_label or signal.stop_label
        try:
            plan = exit_plan.plan_exit(
                signal.price,
                side=signal.side,
                tick=TICK,
                stop_rule="price",
                stop_param=stop,
                target_param=lim.target_r,
                entry_time=now.time(),
                flat_by=NSE_FLAT_BY,
            )
        except exit_plan.PlanError as exc:
            say("exit_plan", "skipped", f"No plan: {exc}", "market-analyst")
            return out
        say(
            "exit_plan",
            "set",
            f"Stop {_rs(plan.stop)} ({stop_label}), target {_rs(plan.target)} "
            f"({plan.target_r:g}R), out by {clock12(NSE_FLAT_BY)} either way.",
            "market-analyst",
            entry=plan.entry,
            stop=plan.stop,
            target=plan.target,
            r=plan.target_r,
        )

        # 3. the instrument
        try:
            position = await self._position(signal, lim, plan, now)
        except ins.Unavailable as exc:
            say("instrument", "skipped", f"Not traded: {exc}.", "options-strategy-agent")
            return out
        value0 = ins.entry_value(position, plan.entry, now)
        if position.kind != "equity":
            what = "modelled" if position.modelled else "from the broker"
            if position.kind == "future":
                way = "bought" if signal.side == "buy" else "sold"
                price_words = f"{way} at {_rs(value0)}"
            else:
                price_words = f"{_rs(abs(value0))} a unit {'paid' if value0 >= 0 else 'taken in'}"
            say(
                "instrument",
                "chosen",
                f"Traded as {position.contract}, lots of {position.lot_size}; {price_words} "
                f"({what}). Prices: {position.price_source}.",
                "options-strategy-agent",
                kind=position.kind,
                contract=position.contract,
                lot_size=position.lot_size,
                structure=position.structure,
                legs=position.legs_json(),
                unit_value=round(value0, 2),
                modelled=position.modelled,
                price_source=position.price_source,
                position=position_state(
                    position
                ),  # what a refused one would have made (refused.py)
            )

        # 4. the odds (the underlying's); R after costs, an option's as a share of what it loses at
        # the stop, priced at the size the trade will take: the brokerage is a flat ₹20 an order
        # over ₹66,667, so costs a unit at what the most-a-trade-may-lose alone allows read far
        # cheaper than at a position cap's few shares
        committed = sum(o.capital for o in book.open.values())
        cash = lim.capital + book.realized_net - committed
        cost_per_unit = self._costs_at_size(
            signal, plan, position, value0, lim, cash, now, broker_path=self.broker_path
        )
        tm_plan = timemachine.TradePlan(
            signal.symbol,
            signal.side,
            book.day,
            plan.entry,
            plan.stop,
            plan.target,
            entry_slot=entry_slot(now),
            setup=signal.playbook,
            # a widened stop is a distance, not the opening range's middle, on every past day too
            stop_rule="or_mid" if signal.playbook == "orb" and stop == signal.stop else "pct",
        )
        try:
            doc = self.odds_seen.get(tm_plan) if self.odds_seen is not None else None
            if doc is None:
                doc = await asyncio.to_thread(
                    timemachine.run,
                    [*await self._history_for(signal.symbol, now), *aggregate(today, NSE)],
                    tm_plan,
                    market=NSE,
                    tick=TICK,
                    replays=self.replays,
                    until=NSE_FLAT_BY,
                    chart=False,  # nothing here draws the fan chart
                )
                if self.odds_seen is not None:
                    self.odds_seen[tm_plan] = doc
        except timemachine.TimeMachineError as exc:
            say("odds", "skipped", f"No odds, so no trade: {exc}.", "backtesting-agent")
            return out
        mc = timemachine.with_costs(doc["mc"], cost_per_unit, tm_plan.risk)
        lean = timemachine.lean(mc)
        edge = (lean[0] * 100) if lean else -100.0
        odds = {
            "p_target": mc["p_target"],
            "p_stop": mc["p_stop"],
            "p_neither": mc["p_neither"],
            "avg_R": mc["avg_R"],
            "avg_R_after_costs": mc["avg_R_after_costs"],
            "edge_points": round(edge, 1),
            "verdict": doc["verdict"],
            "seed": mc["seed"],
            "replays": mc["replays"],
            "pool_sessions": mc["pool_sessions"],
            "history": {k: doc["history"].get(k) for k in ("triggered", "target", "stop", "close")},
        }
        words = (
            f"{doc['verdict']} Edge {edge:+.1f} points against break-even; average R after costs "
            f"{mc['avg_R_after_costs']:+.2f} ({mc['replays']:,} replays of {mc['pool_sessions']} "
            f"sessions, seed {mc['seed']})."
        )
        if edge < lim.min_edge:
            say(
                "odds",
                "skipped",
                f"{words} Under the {lim.min_edge:+g}-point minimum: skipped.",
                "backtesting-agent",
                **odds,
            )
            return out
        least_r, guard = lim.least_r(signal.symbol)
        if least_r is not None and mc["avg_R_after_costs"] < least_r:
            say(
                "odds",
                "skipped",
                f"{words} Under the {least_r:+g}R least average R after costs: skipped.",
                "backtesting-agent",
                guard=guard,
                **odds,
            )
            return out
        say("odds", "pass", words, "backtesting-agent", **odds)

        # 5. the size
        sized = self._size(
            signal, plan, position, value0, lim, cash, cost_per_unit, now,
            broker_path=self.broker_path,
        )  # fmt: skip
        if isinstance(sized, str):
            say("size", "skipped", f"Not sized: {sized}", "portfolio-manager-agent")
            return out
        quantity, max_loss, capital_unit, size_words, bound_by = sized
        # what the round trip costs, as a share of what the trade risks at its stop
        cost_r = cost_per_unit / plan.risk if plan.risk > 0 else None
        if lim.max_cost_r is not None and cost_r is not None and cost_r > lim.max_cost_r:
            say(
                "size",
                "skipped",
                f"Not traded: at {quantity} its round trip costs {_rs(cost_per_unit * quantity)}, "
                f"{cost_r:.2f}R of the {_rs(plan.risk * quantity)} it risks at its stop, over the "
                f"{lim.max_cost_r:g}R most. A stop this close leaves the costs too big a share.",
                "portfolio-manager-agent",
                guard="max_cost_r",
                quantity=quantity,
                cost_r=round(cost_r, 3),
            )
            return out
        say(
            "size",
            "pass",
            size_words,
            "portfolio-manager-agent",
            quantity=quantity,
            lots=quantity // position.lot_size,
            value=round(capital_unit * quantity, 2),
            max_loss=round(max_loss, 2),
            bound_by=bound_by,
            cost_r=round(cost_r, 3) if cost_r is not None else None,
        )

        # 6. the day-trading risk budget
        order, rr = self._order(signal, plan, position, value0, quantity, capital_unit)
        verdict = risk_budget.check(
            [order],
            risk_budget.RiskLimits(
                max_loss_per_trade=lim.max_loss_per_trade * 1.0001,
                max_daily_loss=lim.max_daily_loss,
                max_trades_per_day=lim.max_trades_per_day,
                max_orders_per_day=lim.max_trades_per_day * 2,
                min_reward_risk=rr,
                max_position_pct=None,
                allow_short=lim.allow_short,
            ),
            cash=cash,
            holdings={
                o.order_symbol: risk_budget.Holding(o.quantity * o.sign, o.capital)
                for o in book.open.values()
            },
            placed_today=book.placed,
            state=risk_budget.MarketState(
                now=now,
                session_close=st.session.closes if st.session else None,
                fno_ban=book.lists.get("fno_ban") or frozenset(),
                results_today=book.lists.get("results") or frozenset(),
            ),
            tick=TICK,
        )["results"][0]
        if verdict["verdict"] == "BLOCK":
            say(
                "risk",
                "blocked",
                "Blocked by the day's risk budget: " + "; ".join(verdict["reasons"]) + ".",
                "risk-manager",
                reasons=verdict["reasons"],
            )
            return out
        missing = [k for k in ("fno_ban", "results") if book.lists.get(k) is None]
        names = " and ".join(LIST_NAMES[k] for k in missing)
        note = (
            f" NSE's {names} for today could not be read, so it was not checked." if missing else ""
        )
        say(
            "risk",
            "pass",
            f"Within the day's risk budget.{note}",
            "risk-manager",
            fingerprint=verdict["fingerprint"],
            missing_lists=missing,
        )

        # 7. the risk gate (a real day only)
        if self.mode != "replay":
            extra: dict[str, Any] = {}
            if position.kind != "equity":
                extra["position_value"] = capital_unit * quantity
                extra["reference_price"] = plan.entry
            if position.kind == "option":
                extra["option_legs"] = self._grounded(position, quantity)
            symbol = signal.symbol if position.kind == "equity" else position.contract
            if signal.symbol not in dv.INDICES:
                # the correlation constraint: the stock's last daily returns against NIFTY's
                stock = daily_returns(book.history.get(signal.symbol, []))
                nifty = daily_returns(await self._nifty_history())
                if len(stock) and len(nifty):
                    extra["recent_returns"] = stock
                    extra["benchmark"] = SeriesBenchmark(nifty)
            blocked = await self._gate(
                symbol, signal.side, quantity, value0 if value0 > 0 else plan.entry, lim.capital,
                **extra,
            )  # fmt: skip
            if blocked:
                say("risk", "blocked", f"The risk gate refused it: {blocked}", "risk-manager")
                return out

        # 8 (live mode, or a dry run of it). a ticket for the broker instead of a paper fill
        if self.broker_path:
            from src.orchestrator import live

            if position.kind != "equity":
                say(
                    "order",
                    "blocked",
                    "Live trading takes stocks only for now: futures and option structures stay "
                    "on paper.",
                    "execution-agent",
                )
                return out
            dry_run = self.mode == "dry_run"
            autonomous = dry_run or get_settings().orchestrator_live_autonomy == "on"
            ticket_plan = {
                "entry": plan.entry, "stop": plan.stop, "target": plan.target,
                "reference": plan.entry, "risk_fingerprint": verdict["fingerprint"],
                "playbook": signal.playbook, "signal": signal.reason,
                "stop_label": signal.stop_label, "max_loss": round(max_loss, 2),
                "capital": round(capital_unit * quantity, 2), "odds": odds,
                "flat_by": f"{NSE_FLAT_BY:%H:%M}", "label": label,
            }  # fmt: skip
            async with self.session_factory() as db:
                ticket = await live.open_entry(
                    db,
                    live.Entry(
                        book.day, self.run_id, signal.symbol, signal.side, quantity,
                        self._ticket_words(signal, plan, quantity, max_loss, label), ticket_plan,
                        dry_run=dry_run,
                    ),
                    autonomous=autonomous,
                )  # fmt: skip
            book.taken.add(signal.symbol)
            book.placed.append(
                risk_budget.PlacedToday(order.symbol, order.side, "entry", round(max_loss, 2))
            )
            if autonomous:
                ticket = await live.submit(
                    self.session_factory, ticket.id, self.adapter_factory(), dry_run=dry_run
                )
            book.tickets[ticket.id] = ticket.status
            verdict_word, words = ticket_said(ticket)
            say(
                "order", verdict_word, words, "execution-agent",
                ticket_id=str(ticket.id), phrase=ticket.phrase, live=True,
            )  # fmt: skip
            return out

        # 8. the paper fill
        entry_costs = position.costs(plan.entry, now, quantity, opening=True, side=signal.side)
        row_id = uuid.uuid4()
        if not self.persist:
            self.records[row_id] = {
                "day": book.day, "symbol": signal.symbol, "playbook": signal.playbook,
                "side": signal.side, "instrument": position.kind, "status": "open",
                "max_loss": round(max_loss, 2), "net_pnl": None, "entered": f"{now:%H:%M}",
            }  # fmt: skip
        async with self._db() as db:
            db.add(
                OrchestratorTrade(
                    id=row_id,
                    day=book.day,
                    mode=self.mode,
                    run_id=self.run_id,
                    playbook=signal.playbook,
                    symbol=signal.symbol,
                    side=signal.side,
                    quantity=quantity,
                    entry_at=now.replace(tzinfo=IST),
                    entry_price=plan.entry,
                    stop=plan.stop,
                    target=plan.target,
                    flat_by=f"{NSE_FLAT_BY:%H:%M}",
                    status="open",
                    costs=entry_costs,
                    mark_price=plan.entry,
                    mark_at=now.replace(tzinfo=IST),
                    odds=odds,
                    details={
                        "signal": signal.reason,
                        "stop_label": signal.stop_label,
                        "max_loss": round(max_loss, 2),
                        "capital": round(capital_unit * quantity, 2),
                        "position": position_state(position),
                    },
                    instrument=position.kind,
                    contract=None if position.kind == "equity" else position.contract,
                    lot_size=position.lot_size,
                    legs=position.legs_json(),
                    entry_value=value0,
                    mark_value=value0,
                    price_source=position.price_source,
                    modelled=position.modelled,
                )
            )
            await db.commit()
        book.taken.add(signal.symbol)
        book.open[signal.symbol] = Open(
            row_id,
            signal.symbol,
            signal.playbook,
            signal.side,
            quantity,
            plan.entry,
            plan.stop,
            plan.target,
            NSE_FLAT_BY,
            max_loss,
            entry_costs,
            checked_through=now,
            position=position,
            entry_value=value0,
            capital=capital_unit * quantity,
        )
        book.placed.append(
            risk_budget.PlacedToday(order.symbol, order.side, "entry", round(max_loss, 2))
        )
        say(
            "order",
            "filled",
            self._fill_words(signal, position, plan, quantity, value0, entry_costs, label),
            "execution-agent",
            trade_id=str(row_id),
            quantity=quantity,
            price=plan.entry,
            unit_value=round(value0, 2),
        )
        return out

    @staticmethod
    def _unit_costs(
        signal: Signal,
        plan: exit_plan.ExitPlan,
        position: ins.Position,
        now: datetime,
        quantity: int,
    ) -> float:
        """The round trip's costs a unit at `quantity`, in the underlying's terms: an option moves
        less than its underlying, so its costs are counted as the share they are of what it loses
        at the stop."""
        quantity = max(1, quantity)
        if position.kind == "equity":
            return round_trip_costs(plan.entry, quantity, signal.side) / quantity
        if position.kind == "future":
            return (
                position.costs(plan.entry, now, quantity, opening=True, side=signal.side)
                + position.costs(plan.entry, now, quantity, opening=False, side=signal.side)
            ) / quantity
        quantity = max(position.lot_size, quantity // position.lot_size * position.lot_size)
        worth = position.unit_value(plan.entry, now)
        move = worth - position.unit_value(plan.stop, now)
        paid = ins.entry_value(position, plan.entry, now)
        costs = (paid - worth) * quantity  # a real asking price is over what buyers bid
        for opening in (True, False):
            costs += position.costs(plan.entry, now, quantity, opening=opening, side=signal.side)
        return costs / (max(move, TICK) * quantity) * plan.risk

    @classmethod
    def _costs_at_size(
        cls,
        signal: Signal,
        plan: exit_plan.ExitPlan,
        position: ins.Position,
        value0: float,
        lim: Limits,
        cash: float,
        now: datetime,
        *,
        broker_path: bool = False,
    ) -> float:
        """The round trip's costs a unit at the size the trade will take."""
        q0 = max(1, int(lim.max_loss_per_trade // max(plan.risk, TICK)))
        costs = cls._unit_costs(signal, plan, position, now, q0)
        preview = cls._size(
            signal, plan, position, value0, lim, cash, costs, now, broker_path=broker_path
        )
        if not isinstance(preview, str) and preview[0] > 0:
            costs = cls._unit_costs(signal, plan, position, now, preview[0])
        return costs

    @classmethod
    def sized_alone(
        cls,
        signal: Signal,
        plan: exit_plan.ExitPlan,
        position: ins.Position,
        now: datetime,
        lim: Limits,
    ) -> tuple[int, float] | str:
        """(quantity, the most it can lose with costs) with all the capital free, or why none."""
        value0 = ins.entry_value(position, plan.entry, now)
        costs = cls._costs_at_size(signal, plan, position, value0, lim, lim.capital, now)
        sized = cls._size(signal, plan, position, value0, lim, lim.capital, costs, now)
        return sized if isinstance(sized, str) else (sized[0], sized[1])

    @staticmethod
    def _size(
        signal: Signal,
        plan: exit_plan.ExitPlan,
        position: ins.Position,
        value0: float,
        lim: Limits,
        cash: float,
        cost_per_unit: float,
        now: datetime,
        *,
        broker_path: bool = False,
    ) -> tuple[int, float, float, str, str] | str:
        """(quantity, the most it can lose with costs, capital a unit, words, what bound it), or
        why it cannot be sized."""
        if position.kind in ("equity", "future"):
            basis = position.basis
            margin = position.kind == "future"
            capital_unit = (plan.entry + basis) * (lim.futures_margin_pct / 100 if margin else 1)
            # live: the position cap holds at the dearest fill the order may still take (half the
            # stop's distance past the plan, src.orchestrator.live), where the risk gate's house
            # limit judges it
            pct = lim.max_position_pct
            if broker_path and plan.entry > 0:
                pct *= plan.entry / (plan.entry + abs(plan.entry - plan.stop) / 2)
            limits = budget.BudgetLimits(
                budget=lim.capital,
                max_loss_per_trade=lim.max_loss_per_trade,
                max_position_pct=pct,
                min_reward_risk=lim.target_r * 0.99,
            )
            try:
                size = budget.size_trade(
                    signal.symbol,
                    signal.side,
                    plan.entry + basis,
                    plan.stop + basis,
                    plan.target + basis,
                    limits,
                    tick=TICK,
                    lot_size=position.lot_size,
                    cash=cash,
                    cost_per_unit=cost_per_unit,
                    capital_per_unit=capital_unit if margin else None,
                )
            except budget.SizeError as exc:
                return str(exc)
            if not size.ok:
                return size.refusal or "nothing fits"
            if margin:
                lots = size.quantity // position.lot_size
                words = (
                    f"{lots} lot{'s' if lots != 1 else ''} of {position.lot_size} "
                    f"({size.quantity} units, {_rs0(capital_unit * size.quantity)} of margin), "
                    f"bound by the {size.bound_by}: {_rs0(size.max_loss_with_costs)} at the stop "
                    "with costs."
                )
            else:
                words = (
                    f"{size.quantity} shares ({_rs0(size.value)}), bound by the {size.bound_by}: "
                    f"{_rs0(size.max_loss_with_costs)} at the stop with costs."
                )
            return size.quantity, size.max_loss_with_costs, capital_unit, words, size.bound_by
        # an option structure: sized on everything it can lose, or a bought index option on what
        # it loses at the stop
        per_unit = dv.max_loss_per_unit(position.legs, value0)
        if per_unit <= 0:
            return "the structure has nothing at risk, so it has no size"
        lot = position.lot_size
        if position.at_stop:
            lot_loss = ins.lot_loss_at_stop(position, levels_of(plan, now))
            lot_capital = value0 * lot
        else:
            lot_costs = position.costs(plan.entry, now, lot, opening=True, side=signal.side) * 2
            lot_loss, lot_capital = ins.option_lot(position.legs, value0, lot, lot_costs)
        capital_unit = lot_capital / lot
        caps = {
            "most a trade may lose": math.floor(lim.max_loss_per_trade / lot_loss),
            "position cap": math.floor(
                lim.capital * lim.max_position_pct / 100 / (capital_unit * lot)
            ),
            "cash available": math.floor(max(cash, 0) / (capital_unit * lot)),
        }
        if position.at_stop:
            caps["most an option trade may cost"] = math.floor(
                lim.money.dearest_option / lot_capital
            )
        bound_by, lots = min(caps.items(), key=lambda kv: kv[1])
        what = "premium" if value0 > 0 else "spread less the credit"
        if lots < 1:
            if bound_by == "most a trade may lose" and not position.at_stop:
                return (
                    f"one lot of {lot} can lose {_rs0(lot_loss)} (the whole {what} and costs), "
                    f"over the {_rs0(lim.max_loss_per_trade)} a trade may lose."
                )
            ties = f"ties up {_rs0(lot_capital)}"
            if position.at_stop:
                ties = f"costs {_rs0(lot_capital)} and can lose {_rs0(lot_loss)} at the stop"
            return f"one lot {ties}, more than the {bound_by} allows."
        quantity = lots * lot
        max_loss = lots * lot_loss
        if position.at_stop:
            words = (
                f"{lots} lot{'s' if lots != 1 else ''} of {lot} ({quantity} units, "
                f"{_rs0(capital_unit * quantity)} to buy), bound by the {bound_by}: "
                f"{_rs0(max_loss)} at the stop with costs. All it cost could be lost only if "
                "nobody watched the stop."
            )
            return quantity, max_loss, capital_unit, words, bound_by
        words = (
            f"{lots} lot{'s' if lots != 1 else ''} of {lot} ({quantity} units), bound by the "
            f"{bound_by}: at most {_rs0(max_loss)} can be lost (the whole {what} and costs)."
        )
        return quantity, max_loss, capital_unit, words, bound_by

    def _order(
        self,
        signal: Signal,
        plan: exit_plan.ExitPlan,
        position: ins.Position,
        value0: float,
        quantity: int,
        capital_unit: float,
    ) -> tuple[risk_budget.ProposedOrder, float | None]:
        """The order the day-trading risk budget checks, and the reward:risk it must show."""
        rr = Limits.resolve(self.overrides).target_r * 0.99
        if position.kind == "equity":
            return (
                risk_budget.ProposedOrder(
                    signal.symbol, signal.side, quantity, stop=plan.stop, target=plan.target,
                    plan_entry=plan.entry, stop_at_broker=False,
                ),
                rr,
            )  # fmt: skip
        if position.kind == "future":
            b = position.basis
            return (
                risk_budget.ProposedOrder(
                    position.contract, signal.side, quantity, stop=plan.stop + b,
                    target=plan.target + b, plan_entry=plan.entry + b, segment="fno",
                    underlying=signal.symbol, capital_per_unit=capital_unit, stop_at_broker=False,
                ),
                rr,
            )  # fmt: skip
        if position.at_stop:
            # one bought option, by its own values at the underlying's stop and target
            paid = _tick(value0)
            at_stop = _tick(position.unit_value(plan.stop, signal.at))
            at_target = _tick(position.unit_value(plan.target, signal.at))
            return (
                risk_budget.ProposedOrder(
                    position.contract, "buy", quantity, plan_entry=paid,
                    stop=max(TICK, min(at_stop, paid - TICK)), target=max(at_target, paid + TICK),
                    segment="fno", underlying=signal.symbol, capital_per_unit=capital_unit,
                    stop_at_broker=False,
                ),
                None,
            )  # fmt: skip
        # an option structure: bought for what it can lose; the underlying's plan already showed
        # its reward:risk, so none is asked of the premium
        per_unit = dv.max_loss_per_unit(position.legs, value0)
        reward = max(position.unit_value(plan.target, signal.at) - value0, TICK)
        return (
            risk_budget.ProposedOrder(
                position.contract, "buy", quantity, stop=TICK, target=per_unit + TICK + reward,
                plan_entry=per_unit + TICK, segment="fno", underlying=signal.symbol,
                capital_per_unit=capital_unit, stop_at_broker=False,
            ),
            None,
        )  # fmt: skip

    @staticmethod
    def _grounded(position: ins.Position, quantity: int) -> list[Any]:
        from src.engine.options_grounding import GroundedLeg

        expiry = position.expiry.isoformat() if position.expiry else ""
        return [
            GroundedLeg(leg.option_type, leg.strike, expiry, leg.action, quantity,
                        position.entry_prices.get(leg.label(), 0.0), True)
            for leg in position.legs
        ]  # fmt: skip

    @staticmethod
    def _ticket_words(
        signal: Signal, plan: exit_plan.ExitPlan, quantity: int, max_loss: float, label: str
    ) -> str:
        verb = "Buy" if signal.side == "buy" else "Sell short"
        return (
            f"{verb} {quantity} {signal.symbol} at market, live ({label}): planned entry "
            f"{_rs(plan.entry)}, stop {_rs(plan.stop)}, target {_rs(plan.target)}, out by "
            f"{clock12(NSE_FLAT_BY)}. The most it can lose: {_rs0(max_loss)} with costs."
        )

    @staticmethod
    def _fill_words(
        signal: Signal,
        position: ins.Position,
        plan: exit_plan.ExitPlan,
        quantity: int,
        value0: float,
        costs: float,
        label: str,
    ) -> str:
        levels = (
            f"stop {_rs(plan.stop)}, target {_rs(plan.target)} on {signal.symbol}, out by "
            f"{clock12(NSE_FLAT_BY)}. Costs so far {_rs(costs)}."
        )
        if position.kind == "equity":
            verb = "Bought" if signal.side == "buy" else "Sold short"
            return (
                f"{verb} {quantity} {signal.symbol} at {_rs(plan.entry)} on paper ({label}): "
                + levels
            )
        lots = quantity // position.lot_size
        if position.kind == "future":
            verb = "Bought" if signal.side == "buy" else "Sold"
            return (
                f"{verb} {lots} lot{'s' if lots != 1 else ''} of {position.contract} at "
                f"{_rs(value0)} on paper ({label}): " + levels
            )
        way = "paid" if value0 >= 0 else "taken in"
        return (
            f"Opened {lots} lot{'s' if lots != 1 else ''} of {position.contract} on paper "
            f"({label}), {_rs(abs(value0))} a unit {way}: " + levels
        )

    async def _gate(
        self,
        symbol: str,
        side: str,
        quantity: int,
        price: float,
        capital: float,
        *,
        stop_exit: bool = False,
        position_value: float | None = None,
        reference_price: float | None = None,
        option_legs: list[Any] | None = None,
        recent_returns: Any = None,
        benchmark: Any = None,
    ) -> str | None:
        """The risk gate's answer: None when it passes, the reason when it refuses."""
        from src.orchestration.kill_switch import KillSwitchTrippedError
        from src.orchestration.risk_gate import OrderIntentRejectedError, create_order_intent

        try:
            async with self.session_factory() as db:
                await create_order_intent(
                    db,
                    mode="live" if self.broker_path else "paper",
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    proposed_price=price,
                    reference_price=reference_price or price,
                    proposed_position_value=(
                        position_value if position_value is not None else price * quantity
                    ),
                    portfolio_value=capital,
                    regulatory_provider=regulatory_provider(),
                    option_legs=option_legs,
                    stop_loss_exit=stop_exit,
                    recent_returns=recent_returns,
                    benchmark_provider=benchmark,
                    correlation_threshold=get_settings().orchestrator_max_correlation,
                )
        except KillSwitchTrippedError:
            return f"the {'live' if self.broker_path else 'paper'} kill switch is tripped"
        except OrderIntentRejectedError as exc:
            return "; ".join(getattr(exc, "reasons", []) or [str(exc)])
        return None

    # ---- open trades, each minute

    async def manage(self, source: Any, now: datetime, st: StateAt) -> list[Decision]:
        from src.orchestrator.loop import Decision

        book = self.book
        if book is None:
            return []
        out: list[Decision] = []
        if self.broker_path:
            out += await self._live_sync(now, st)
        for symbol, trade in list(book.open.items()):
            if trade.exiting is not None:
                continue  # live: its exit is at the broker
            bars = [
                b
                for b in source.minute_bars(book.day, symbol, now)
                if b.start >= trade.checked_through
            ]
            flat_at = datetime.combine(book.day, trade.flat_by)
            exit_price: float | None = None
            reason = ""
            mark = None
            for bar in bars:
                mark = bar.close
                ended = bar_exit(bar, trade.side, trade.stop, trade.target, flat_at)
                if ended is not None:
                    exit_price, reason = ended
                    exit_at = bar.start + timedelta(minutes=1)
                    break
            if exit_price is None:
                if bars:
                    trade.checked_through = bars[-1].start + timedelta(minutes=1)
                    await self._mark(trade, mark, trade.checked_through, now)
                    if mark is not None:
                        out += self._move_alert(trade, mark, now, st)
                if trade.needs_stop and trade.stop_asked != now:
                    out += await self._live_stop(trade, now, st)
                continue
            if self.broker_path:
                out += await self._live_exit(trade, exit_price, reason, now, st)
                continue
            worth, bid = await self._worth(trade, exit_price, exit_at, now)
            if self.mode != "replay":
                exit_value = worth
                derivative = trade.position.kind != "equity"
                held = await self._gate(
                    trade.order_symbol,
                    "sell" if trade.side == "buy" else "buy",
                    trade.quantity,
                    exit_value if exit_value > 0 else exit_price,
                    Limits.resolve(self.overrides).capital,
                    stop_exit=reason == "stop",
                    # The position limit is held to what an order leaves open, and an exit leaves
                    # nothing: a short sized at the cap is worth more at its stop than at entry.
                    position_value=0.0,
                    reference_price=exit_price if derivative else None,
                )
                if held:
                    if symbol not in book.held_said:
                        book.held_said.add(symbol)
                        out.append(
                            Decision(
                                now,
                                st.state,
                                "exit",
                                "held",
                                f"{symbol}'s {reason.replace('_', ' ')} exit is held: {held}. "
                                "It is tried again each minute.",
                                agent="risk-manager",
                                symbol=symbol,
                                playbook=trade.playbook,
                            )
                        )
                    continue
            out.append(
                await self._close(trade, exit_price, exit_at, reason, st, worth if bid else None)
            )
        return out

    async def _worth(
        self, trade: Open, price: float, at: datetime, now: datetime
    ) -> tuple[float, bool]:
        """(what a unit is worth with the underlying at `price`, whether that is a real bid). On a
        real paper day a bought index option is sold at what buyers bid for it now; its model
        prices it on a past day, with no bid, or when the exit is found long after its minute."""
        contract = trade.position.quote_symbol
        if self.mode == "paper" and contract and now - at <= QUOTE_FRESH:
            reader = self._derivatives_reader()
            try:
                if reader is not None:
                    quote = await asyncio.wait_for(reader.get_quote(contract), QUOTE_SECONDS)
                    if quote.bid and quote.bid > 0:
                        return quote.bid, True
            except Exception as exc:  # noqa: BLE001 - an exit never waits for a quote
                logger.warning("orchestrator.quote_failed", contract=contract, error=str(exc))
        return trade.position.unit_value(price, at), False

    def _move_alert(self, trade: Open, price: float, now: datetime, st: StateAt) -> list[Decision]:
        """day-trader-skill's percent-move alert: once each way, past the operator's threshold."""
        from src.orchestrator.loop import Decision

        if self.mode == "replay":
            return []
        pct = (price / trade.entry - 1) * 100
        way = "up" if pct > 0 else "down"
        if abs(pct) < get_settings().orchestrator_move_alert_pct or way in trade.moved:
            return []
        trade.moved.add(way)
        favour = (way == "up") == (trade.side == "buy")
        return [
            Decision(
                now, st.state, "move", way,
                f"{trade.symbol} is {abs(pct):.2f}% {way} from the entry at {_rs(trade.entry)}, "
                f"{'for' if favour else 'against'} the trade: {_rs(price)} now, stop "
                f"{_rs(trade.stop)}, target {_rs(trade.target)}.",
                agent="execution-agent", symbol=trade.symbol, playbook=trade.playbook,
                details={"price": price, "pct": round(pct, 2)},
            )
        ]  # fmt: skip

    def open_symbols(self) -> list[str]:
        return sorted(self.book.open) if self.book else []

    async def close_all(self, source: Any, now: datetime, st: StateAt) -> list[Decision]:
        """Anything still open after the session (a feed that stopped early), closed at its last
        price."""
        book = self.book
        if book is None:
            return []
        out = await self._live_sync(now, st) if self.broker_path else []
        for symbol, trade in list(book.open.items()):
            bars = source.minute_bars(book.day, symbol, now)
            price = bars[-1].close if bars else trade.entry
            if self.broker_path:
                if trade.exiting is None:
                    out += await self._live_end(trade, price, now, st)
                continue
            worth, bid = await self._worth(trade, price, now, now)
            out.append(
                await self._close(trade, price, now, "session_end", st, worth if bid else None)
            )
        return out

    # ---- live mode (Phase 7): tickets, fills, stops, exits

    async def settle(self, now: datetime, st: StateAt) -> list[Decision]:
        """Live, between the minutes: while the broker holds an order, or one waits for a yes, the
        order book is read at every tick, so a filled entry has its stop within seconds."""
        book = self.book
        waiting = ("waiting", "approved", "submitted", "unknown")
        if not self.broker_path or book is None:
            return []
        if not any(status in waiting for status in book.tickets.values()):
            return []
        return await self._live_sync(now, st)

    async def _live_sync(self, now: datetime, st: StateAt) -> list[Decision]:
        """Live mode's look at the broker: waiting entries past their time expire, the broker's
        order book settles what was sent, an entry a person approved is sent if it was not yet, and
        each change is said once. A filled entry opens its trade at the broker's price and puts its
        stop at the broker; a filled stop or exit closes it at the broker's price."""
        from src.orchestrator import live

        book = self.book
        assert book is not None
        adapter = self.adapter_factory()
        await live.expire(self.session_factory, book.day)
        await live.reconcile(self.session_factory, adapter, book.day)
        out: list[Decision] = []
        tickets = []
        for t in await live.tickets_for(self.session_factory, book.day):
            if t.status == "approved" and t.kind == "entry":
                t = await live.submit(
                    self.session_factory, t.id, adapter, dry_run=self.mode == "dry_run"
                )
            elif t.status == "approved":  # what it is needed for is worked out again below
                why = "the app stopped before it was sent"
                t = await live.drop(self.session_factory, t.id, why)
            tickets.append(t)
        changed = [
            t for t in tickets
            if book.tickets.get(t.id) != t.status and t.reason != live.SENDING
        ]  # fmt: skip
        for t in changed:
            if t.kind != "entry" or t.status != "filled" or t.trade_id is not None:
                book.tickets[t.id] = t.status
        for trade in list(book.open.values()):
            self._at_broker(trade, tickets)
            if trade.held <= 0:
                out.append(await self._broker_closed(trade, tickets, now, st))
                continue
            for t in changed:
                if t.trade_id == trade.id and t.kind != "entry":
                    out += self._closing_said(trade, t, now, st)
        for t in changed:
            if t.kind != "entry":
                continue
            if t.status != "filled":
                verdict, words = ticket_said(t)
                out.append(self._live_decision(now, st, "order", verdict, words, t))
            elif t.trade_id is None:
                # noted only once its trade is written: until then every look tries again
                out.append(await self._live_filled(t, now, st))
                book.tickets[t.id] = t.status
                out += await self._live_stop(book.open[t.symbol], now, st)
        return out

    @staticmethod
    def _live_decision(
        now: datetime, st: StateAt, step: str, verdict: str, words: str, ticket: Any = None,
        trade: Open | None = None, **details: Any,
    ) -> Decision:  # fmt: skip
        from src.orchestrator.loop import Decision

        if ticket is not None:
            details["ticket_id"] = str(ticket.id)
            if trade is None:
                details["phrase"] = ticket.phrase
        return Decision(
            now, st.state, step, verdict, words, agent="execution-agent",
            symbol=trade.symbol if trade else ticket.symbol,
            playbook=trade.playbook if trade else ticket.plan.get("playbook"),
            details={**details, "live": True},
        )  # fmt: skip

    @staticmethod
    def _at_broker(trade: Open, tickets: Sequence[Any]) -> None:
        """What the broker holds and has done for this trade, from its tickets: they are the record,
        so a restart loses nothing."""
        from src.orchestrator import live

        mine = [t for t in tickets if t.trade_id == trade.id and t.kind != "entry"]
        stops = [t for t in mine if t.kind == "stop"]

        def held_there(kind: str) -> uuid.UUID | None:
            there = (t.id for t in mine if t.kind == kind and t.status in live.AT_BROKER)
            return next(there, None)

        trade.exiting, trade.resting = held_there("exit"), held_there("stop")
        trade.closed = [
            (t.filled_quantity, t.fill_price) for t in mine if t.filled_quantity and t.fill_price
        ]
        trade.needs_stop = trade.resting is None and live.stop_is_due(stops)

    async def _look_again(self, trade: Open) -> Sequence[Any]:
        """The trade's tickets read again after one was sent; what changed is said by the caller."""
        from src.orchestrator import live

        book = self.book
        assert book is not None
        tickets = await live.tickets_for(self.session_factory, book.day)
        self._at_broker(trade, tickets)
        book.tickets.update({t.id: t.status for t in tickets if t.trade_id == trade.id})
        return tickets

    async def _broker_closed(
        self, trade: Open, tickets: Sequence[Any], now: datetime, st: StateAt
    ) -> Decision:
        """The broker filled everything that closes this trade: closed, at its average price."""
        last = [t for t in tickets if t.trade_id == trade.id and t.kind != "entry"
                and t.filled_quantity][-1]  # fmt: skip
        price = live_exit.average_price(trade.closed)
        return await self._close(trade, price, now, last.plan["reason"], st)

    def _closing_said(self, trade: Open, t: Any, now: datetime, st: StateAt) -> list[Decision]:
        """What became of a stop or an exit that did not close its trade."""
        part = f" {t.filled_quantity} of {t.quantity} had filled." if t.filled_quantity else ""
        if t.kind == "exit":
            if t.status == "submitted":
                words = f"{t.words} It is at {t.broker_name} after all."
                return [self._live_decision(now, st, "exit", "sent", words, t, trade)]
            if t.status not in ("failed", "rejected", "cancelled"):
                return []
            words = (
                f"{t.symbol}'s exit was not done: {t.reason}.{part} It is tried again each minute."
            )
            return [self._live_decision(now, st, "exit", "held", words, t, trade)]
        if t.status == "submitted":
            return self._stop_placed(trade, t, now, st)
        if t.status not in ("failed", "rejected", "cancelled"):
            return []
        return self._stop_watched(trade, f"{t.reason}.{part}", now, st)

    def _stop_placed(self, trade: Open, t: Any, now: datetime, st: StateAt) -> list[Decision]:
        assert self.book is not None
        self.book.held_said.discard(f"stop {trade.symbol}")
        verb = "sells" if t.side == "sell" else "buys back"
        words = (
            f"{trade.symbol}'s stop is at {t.broker_name}: it {verb} {t.quantity} once the price "
            f"reaches {_rs(t.plan['stop'])}, with or without this app."
        )
        return [self._live_decision(now, st, "stop", "placed", words, t, trade)]

    def _stop_watched(self, trade: Open, why: str, now: datetime, st: StateAt) -> list[Decision]:
        """No stop at the broker: said once, until one is there."""
        assert self.book is not None
        if f"stop {trade.symbol}" in self.book.held_said:
            return []
        self.book.held_said.add(f"stop {trade.symbol}")
        words = (
            f"{trade.symbol} has no stop at the broker: {why.rstrip('.')}. The app watches the "
            f"stop at {_rs(trade.stop)} itself, each minute, and gets out there; that needs the "
            "app and the connection to be up."
        )
        return [self._live_decision(now, st, "stop", "watched", words, None, trade)]

    async def _live_stop(self, trade: Open, now: datetime, st: StateAt) -> list[Decision]:
        """The trade's stop as an order that rests at the broker."""
        from src.orchestrator import live

        trade.stop_asked = now
        adapter = self.adapter_factory()
        if adapter is None:
            return self._stop_watched(trade, "no broker is connected", now, st)
        try:
            step = await adapter.price_step(trade.symbol)
            trigger = live_exit.trigger_for(trade.side, trade.stop, step)
        except Exception as exc:  # noqa: BLE001 - tried again the next minute
            why = f"the stock's price step could not be read ({exc})"
            return self._stop_watched(trade, why, now, st)
        verb = "Sell" if trade.side == "buy" else "Buy back"
        words = f"{verb} {trade.held} {trade.symbol} if the price reaches {_rs(trigger)}, live."
        ticket = await self._closing_ticket(trade, "stop", words, trigger)
        ticket = await live.submit(self.session_factory, ticket.id, adapter)
        await self._look_again(trade)
        if ticket.status == "submitted":
            return self._stop_placed(trade, ticket, now, st)
        return self._stop_watched(trade, ticket.reason or ticket.status, now, st)

    async def _closing_ticket(
        self, trade: Open, reason: str, words: str, trigger: float | None = None
    ) -> Any:
        """The ticket of an order for all that is still held of a trade, on its entry's yes."""
        from src.orchestrator import live

        assert self.book is not None
        async with self.session_factory() as db:
            row = await db.get(OrchestratorTrade, trade.id)
            approved_by = (row.details or {}).get("approved_by") if row is not None else None
            return await live.open_exit(
                db, day=self.book.day, run_id=self.run_id, trade_id=trade.id, symbol=trade.symbol,
                side="sell" if trade.side == "buy" else "buy", quantity=trade.held, reason=reason,
                words=words, approved_by=approved_by, trigger=trigger,
            )  # fmt: skip

    async def _live_filled(self, t: Any, now: datetime, st: StateAt) -> Decision:
        """An entry the broker filled: the trade, at the broker's average price."""
        from src.orchestrator.loop import Decision

        book = self.book
        assert book is not None
        plan, price = t.plan, float(t.fill_price)
        quantity = t.filled_quantity or t.quantity  # a part, when the rest was cancelled
        max_loss = round(float(plan.get("max_loss") or 0.0) * quantity / t.quantity, 2)
        position = ins.equity(t.symbol)
        costs = position.costs(price, now, quantity, opening=True, side=t.side)
        flat_by = time.fromisoformat(plan.get("flat_by") or f"{NSE_FLAT_BY:%H:%M}")
        row_id = uuid.uuid4()
        async with self.session_factory() as db:
            db.add(
                OrchestratorTrade(
                    id=row_id, day=book.day, mode="live", run_id=self.run_id,
                    playbook=plan.get("playbook") or "", symbol=t.symbol, side=t.side,
                    quantity=quantity, entry_at=now.replace(tzinfo=IST), entry_price=price,
                    stop=plan["stop"], target=plan["target"], flat_by=flat_by.strftime("%H:%M"),
                    status="open", costs=costs, mark_price=price, mark_at=now.replace(tzinfo=IST),
                    odds=plan.get("odds"),
                    details={
                        "signal": plan.get("signal"), "stop_label": plan.get("stop_label"),
                        "max_loss": max_loss, "capital": round(price * quantity, 2),
                        "ordered": t.quantity,
                        "position": position_state(position), "ticket_id": str(t.id),
                        "planned_entry": plan.get("entry"), "approved_by": t.decided_by,
                        "broker": t.broker_name, "broker_order_id": t.broker_order_id,
                    },
                    instrument="equity", contract=None, lot_size=1, legs=position.legs_json(),
                    entry_value=price, mark_value=price, price_source="the broker's fill",
                    modelled=False,
                )
            )  # fmt: skip
            from src.models.orchestrator_live_order import OrchestratorLiveOrder

            row = await db.get(OrchestratorLiveOrder, t.id)
            if row is not None:
                row.trade_id = row_id
            await db.commit()
        book.open[t.symbol] = Open(
            row_id, t.symbol, plan.get("playbook") or "", t.side, quantity, price, plan["stop"],
            plan["target"], flat_by, max_loss, costs,
            checked_through=now.replace(second=0, microsecond=0), position=position,
            entry_value=price, capital=price * quantity,
        )  # fmt: skip
        verb = "Bought" if t.side == "buy" else "Sold short"
        part = "" if quantity == t.quantity else f" of the {t.quantity} ordered"
        return Decision(
            now, st.state, "order", "filled",
            f"{verb} {quantity}{part} {t.symbol} at {_rs(price)} live, the broker's fill (planned "
            f"{_rs(plan.get('entry') or price)}): stop {_rs(plan['stop'])}, target "
            f"{_rs(plan['target'])}, out by {clock12(flat_by)}. Costs so far {_rs(costs)}.",
            agent="execution-agent", symbol=t.symbol, playbook=plan.get("playbook"),
            details={
                "trade_id": str(row_id), "ticket_id": str(t.id), "quantity": quantity,
                "price": price, "unit_value": price, "live": True,
            },
        )  # fmt: skip

    async def _live_end(
        self, trade: Open, price: float, now: datetime, st: StateAt
    ) -> list[Decision]:
        """A live trade still open after the session: its exit, or, when the broker has closed it
        without this app, only the record of it."""
        from src.orchestrator import live

        adapter = self.adapter_factory()
        there = await live.shares_at(adapter, trade.symbol) if adapter is not None else None
        if there is None or not live_exit.closed_elsewhere(trade.side, trade.held, there):
            return await self._live_exit(trade, price, "session_end", now, st)
        mean = live_exit.average_price([*trade.closed, (trade.held, price)])
        said = await self._close(trade, mean, now, "session_end", st)
        words = (
            f"{trade.symbol} was closed at the broker outside this app. The record is closed at "
            f"{_rs(price)}, the last price seen here; the broker's own may differ. {said.reason}"
        )
        return [replace(said, reason=words)]

    async def _live_exit(
        self, trade: Open, price: float, reason: str, now: datetime, st: StateAt
    ) -> list[Decision]:
        """A live trade's exit: a ticket sent at once on its entry's yes, once the broker's stop is
        out of the way (`live.submit`). At the stop itself the broker's order goes first, and the
        app sells only when that one has had its time. Not sent: said once, and tried again the next
        minute."""
        from src.orchestrator import live

        book = self.book
        assert book is not None
        if reason == "stop" and trade.resting is not None:
            trade.stop_reached = trade.stop_reached or now
            if not live_exit.stop_had_its_time((now - trade.stop_reached).total_seconds()):
                return []
        what = {
            "stop": "its stop", "target": "its target",
            "flat_by": f"the flat-by time, {clock12(trade.flat_by)}",
            "session_end": "the end of the session",
        }[reason]  # fmt: skip
        verb = "Sell" if trade.side == "buy" else "Buy back"
        for _ in range(2):  # again for the rest, when the stop filled in part meanwhile
            held = trade.held
            words = f"{verb} {held} {trade.symbol} at market, live: {what} ({_rs(price)})."
            ticket = await self._closing_ticket(trade, reason, words)
            ticket = await live.submit(self.session_factory, ticket.id, self.adapter_factory())
            tickets = await self._look_again(trade)
            if trade.held <= 0:  # the stop filled first: that was the exit
                return [await self._broker_closed(trade, tickets, now, st)]
            if trade.held == held:
                break
        if ticket.status in live.AT_BROKER:
            book.held_said.discard(trade.symbol)
            sent = ticket.status == "submitted"
            words = f"{words} Sent to {ticket.broker_name}." if sent else ticket_said(ticket)[1]
            verdict = "sent" if sent else "unknown"
            return [
                self._live_decision(now, st, "exit", verdict, words, ticket, trade, reason=reason)
            ]
        if trade.symbol in book.held_said:
            return []
        book.held_said.add(trade.symbol)
        words = (
            f"{trade.symbol}'s exit at {what} was not sent: {ticket.reason}. It is tried again "
            "each minute."
        )
        return [self._live_decision(now, st, "exit", "held", words, ticket, trade, reason=reason)]

    async def _mark(self, trade: Open, price: float | None, at: datetime, now: datetime) -> None:
        if price is None or self.mode == "replay" or not self.persist:
            return
        worth, _ = await self._worth(trade, price, at, now)
        async with self.session_factory() as db:
            row = await db.get(OrchestratorTrade, trade.id)
            if row is not None:
                row.mark_price, row.mark_at = price, at.replace(tzinfo=IST)
                row.mark_value = worth
                await db.commit()

    async def _close(
        self, trade: Open, price: float, at: datetime, reason: str, st: StateAt,
        bid: float | None = None,
    ) -> Decision:  # fmt: skip
        """`bid`: what a bought index option was really bid when it was sold."""
        from src.orchestrator.loop import Decision

        book = self.book
        assert book is not None
        exit_value = trade.position.unit_value(price, at) if bid is None else bid
        gross = (exit_value - trade.entry_value) * trade.quantity * trade.sign
        exit_costs = trade.position.costs(
            price, at, trade.quantity, opening=False, side=trade.side, value=bid
        )
        costs = trade.entry_costs + exit_costs
        net = gross - costs
        if not self.persist and trade.id in self.records:
            self.records[trade.id].update(
                status="closed", net_pnl=net, gross_pnl=gross, costs=costs, exit_reason=reason
            )
        async with self._db() as db:
            row = await db.get(OrchestratorTrade, trade.id)
            if row is not None:
                row.status, row.exit_at, row.exit_price, row.exit_reason = (
                    "closed",
                    at.replace(tzinfo=IST),
                    price,
                    reason,
                )
                row.gross_pnl, row.costs, row.net_pnl = gross, costs, net
                row.mark_price, row.mark_at = price, at.replace(tzinfo=IST)
                row.exit_value, row.mark_value = exit_value, exit_value
                await db.commit()
        del book.open[trade.symbol]
        book.realized_net += net
        book.trades += 1
        book.wins += int(net > 0)
        book.placed.append(
            risk_budget.PlacedToday(
                trade.order_symbol, "sell" if trade.side == "buy" else "buy", "exit"
            )
        )
        words = {
            "stop": "at its stop",
            "target": "at its target",
            "flat_by": f"at {clock12(trade.flat_by)}, its flat-by time",
            "session_end": "at the end of the session",
        }[reason]
        if trade.position.kind == "equity":
            verb = "Sold" if trade.side == "buy" else "Bought back"
            what = f"{verb} {trade.quantity} {trade.symbol} at {_rs(price)} {words}"
        else:
            what = (
                f"Closed {trade.position.contract} at {_rs(exit_value)} a unit, {trade.symbol} "
                f"{words} ({_rs(price)})"
            )
            if trade.position.quote_symbol:
                what += ", at what buyers bid" if bid else ", by the model (no bid was read)"
        return Decision(
            at,
            st.state,
            "exit",
            reason,
            f"{what}: {_rs0(gross)} before costs, {_rs0(net)} after {_rs(costs)} of costs.",
            agent="execution-agent",
            symbol=trade.symbol,
            playbook=trade.playbook,
            details={
                "trade_id": str(trade.id),
                "price": price,
                "unit_value": round(exit_value, 2),
                "gross": round(gross, 2),
                "costs": round(costs, 2),
                "net": round(net, 2),
                "reason": reason,
                "live": self.mode == "live",
            },
        )

    def status(self) -> dict[str, Any]:
        book = self.book
        if book is None:
            return {"trades": 0, "open": [], "net": 0.0, "wins": 0}
        return {
            "trades": book.trades,
            "wins": book.wins,
            "net": round(book.realized_net, 2),
            "open": [
                {
                    "symbol": o.symbol,
                    "playbook": o.playbook,
                    "side": o.side,
                    "quantity": o.quantity,
                    "entry": o.entry,
                    "stop": o.stop,
                    "target": o.target,
                    "instrument": o.position.kind,
                    "contract": o.position.contract,
                }
                for o in book.open.values()
            ],
        }

    def summary_words(self) -> tuple[str, dict[str, Any]]:
        book = self.book
        if book is None or book.trades == 0:
            return "No trade was taken.", {"trades": 0}
        return (
            f"{book.trades} paper trade{'s' if book.trades != 1 else ''}, {book.wins} won: "
            f"{_rs0(book.realized_net)} after costs.",
            {"trades": book.trades, "wins": book.wins, "net": round(book.realized_net, 2)},
        )


def position_state(position: ins.Position) -> dict[str, Any]:
    """What a position needs to be valued again after a restart."""
    return {
        "kind": position.kind, "contract": position.contract, "lot_size": position.lot_size,
        "legs": [[leg.option_type, leg.strike, leg.action] for leg in position.legs],
        "expiry": position.expiry.isoformat() if position.expiry else None,
        "vol": position.vol, "leg_vols": list(position.leg_vols), "gap_pct": position.gap_pct,
        "basis": position.basis, "offset": position.offset,
        "rate": position.rate, "structure": position.structure,
        "price_source": position.price_source, "modelled": position.modelled,
        "at_stop": position.at_stop, "quote_symbol": position.quote_symbol, "fill": position.fill,
    }  # fmt: skip


def position_from(row: OrchestratorTrade) -> ins.Position:
    """A trade row's position, rebuilt from what its fill kept (`position_state`)."""
    state = (row.details or {}).get("position")
    if not state or state.get("kind") == "equity":
        return ins.equity(row.symbol)
    return ins.Position(
        state["kind"], state["contract"], lot_size=int(state["lot_size"]),
        legs=tuple(dv.Leg(t, float(k), a) for t, k, a in state.get("legs") or []),
        expiry=date.fromisoformat(state["expiry"]) if state.get("expiry") else None,
        vol=state.get("vol"), leg_vols=tuple(state.get("leg_vols") or ()),
        gap_pct=float(state.get("gap_pct") or 0.0), basis=float(state.get("basis") or 0.0),
        offset=float(state.get("offset") or 0.0), rate=float(state.get("rate") or 0.07),
        structure=state.get("structure"), price_source=state.get("price_source") or "",
        modelled=bool(state.get("modelled")), at_stop=bool(state.get("at_stop")),
        quote_symbol=state.get("quote_symbol") or "", fill=state.get("fill"),
    )  # fmt: skip


class _NoSession:
    """Stands in for a session when the trades are not persisted: adds nothing, finds nothing."""

    async def __aenter__(self) -> _NoSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def add(self, row: object) -> None:
        return None

    async def get(self, model: object, key: object) -> None:
        return None

    async def commit(self) -> None:
        return None


async def recent_symbols(db: AsyncSession, *, days: int = 30) -> list[str]:
    """The stocks the playbooks traded, on paper or live, in the last `days` days (replays left
    out): the symbol universe of the daily data jobs and of the fundamentals list."""
    since = (datetime.now(UTC) - timedelta(days=days)).date()
    rows = await db.execute(
        select(OrchestratorTrade.symbol)
        .where(OrchestratorTrade.mode.in_(("paper", "live")), OrchestratorTrade.day >= since)
        .distinct()
    )
    return sorted(str(r[0]) for r in rows.all())


async def paper_account(db: AsyncSession) -> tuple[float, float, list[OrchestratorTrade]]:
    """The playbooks' paper account for the kill switch (src.orchestration.equity): its capital
    (once it has traded on paper at all), what it has realized after costs, and its open trades."""
    rows = await _trades_in(db, "paper")
    if not rows:
        return 0.0, 0.0, []
    realized = sum((r.net_pnl or 0.0) for r in rows if r.status == "closed")
    return get_settings().orchestrator_capital, realized, [r for r in rows if r.status == "open"]


async def live_account(db: AsyncSession) -> tuple[float, list[OrchestratorTrade]]:
    """The playbooks' live trades for the live kill switch: what they realized after costs at the
    broker's fills, and the open ones. The live account's capital is the operator's live starting
    capital, measured once for the whole account."""
    rows = await _trades_in(db, "live")
    realized = sum((r.net_pnl or 0.0) for r in rows if r.status == "closed")
    return realized, [r for r in rows if r.status == "open"]


async def _trades_in(db: AsyncSession, mode: str) -> list[OrchestratorTrade]:
    return list(
        (await db.execute(select(OrchestratorTrade).where(OrchestratorTrade.mode == mode)))
        .scalars()
        .all()
    )
