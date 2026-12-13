"""The trade pipeline: a playbook's signal, step by step, to a paper trade, and that trade to
its exit.

In day-trader-skill's order, each step written to the decision log with its agent and reason:

1. the signal (src.orchestrator.playbooks): a match, not a buy;
2. the exit plan (src.engine.daytrade.exit_plan): the playbook's stop, a target at the operator's
   R, out by 15:10;
3. the odds (src.engine.daytrade.timemachine): the rest of the day replayed from the stock's own
   last sessions; a trade leaning toward its stop by more than the operator allows is skipped;
4. the size (src.engine.daytrade.budget): the most the trade may lose, costs included, decides it;
5. the day-trading risk budget (src.engine.daytrade.risk_budget): the day's loss, trades, entry
   window, shorts, and NSE's F&O ban list and results days;
6. on a real day, the risk gate (src.orchestration.risk_gate): the kill switch first, then
   compliance; a replay has no kill switch to consult and says so;
7. the paper fill, with India's trading costs (src.engine.backtest.friction).

Each minute an open trade is checked against its stop and target on the minute's bar (a bar that
touches both counts as the stop), and closed at the flat-by time otherwise. An exit is never held
back by a day limit; on a real day it still passes the risk gate, so a tripped kill switch holds it
(Phase 6's rule: nothing generates an order intent until the switch is reset), and the decision log
says so each minute until it can go.

One trade per stock per day. Nothing here can place a live order: the mode is paper or replay.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.engine.backtest.friction import compute_leg_costs
from src.engine.daytrade import budget, exit_plan, risk_budget, timemachine
from src.engine.daytrade.market import NSE, NSE_FLAT_BY, Bar, aggregate, clock12
from src.engine.risk.compliance import ReferenceTableRegulatoryDataProvider
from src.models.orchestrator_trade import OrchestratorTrade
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
_REGULATORY = ReferenceTableRegulatoryDataProvider()
LIST_NAMES = {"fno_ban": "F&O ban list", "results": "results calendar"}


def _rs(x: float) -> str:
    return f"₹{x:,.2f}"


def _rs0(x: float) -> str:
    return f"{'-' if x < 0 else ''}₹{abs(x):,.0f}"


@dataclass
class Open:
    id: uuid.UUID
    symbol: str
    playbook: str
    side: str
    quantity: int
    entry: float
    stop: float
    target: float
    flat_by: time
    max_loss: float
    entry_costs: float
    checked_through: datetime  # bars that started before this were checked already


@dataclass
class Book:
    """The day's trading state, mirrored from the rows it writes."""

    day: date
    open: dict[str, Open] = field(default_factory=dict)
    taken: set[str] = field(default_factory=set)  # stocks traded today: one trade a stock a day
    seen: set[tuple[str, str]] = field(default_factory=set)  # (stock, playbook) already weighed
    placed: list[risk_budget.PlacedToday] = field(default_factory=list)
    realized_net: float = 0.0
    trades: int = 0
    wins: int = 0
    history: dict[str, list[Bar]] = field(default_factory=dict)
    lists: dict[str, frozenset[str] | None] = field(default_factory=dict)
    held_said: set[str] = field(default_factory=set)


def round_trip_costs(price: float, quantity: int, side: str) -> float:
    """India's intraday charges for opening and closing `quantity` at `price` (src.engine.backtest.
    friction: brokerage, STT, exchange charges, SEBI fee, stamp duty, GST)."""
    turnover = price * quantity
    entry = compute_leg_costs(turnover=turnover, is_buy=side == "buy", is_delivery=False)
    exit_ = compute_leg_costs(turnover=turnover, is_buy=side != "buy", is_delivery=False)
    return entry.total + exit_.total


def entry_slot(at: datetime) -> int:
    """The last complete 5-minute bar at `at`: the Time Machine's entry bar."""
    minutes = (at.hour * 60 + at.minute) - (NSE.opens.hour * 60 + NSE.opens.minute)
    return max(0, minutes // NSE.bar_minutes - 1)


class Trader:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        mode: str,
        run_id: uuid.UUID | None,
    ) -> None:
        self.session_factory = session_factory
        self.mode = mode
        self.run_id = run_id
        self.book: Book | None = None

    # ---- the day

    def start_day(self, day: date, lists: dict[str, frozenset[str] | None]) -> None:
        self.book = Book(day=day, lists=lists)

    async def load_history(self, source: Any, symbols: Sequence[str]) -> None:
        assert self.book is not None
        raw = await asyncio.to_thread(
            source.history, self.book.day, list(symbols), HISTORY_SESSIONS
        )
        self.book.history = {s: aggregate(bars, NSE) for s, bars in raw.items()}

    # ---- a signal, step by step

    async def consider(self, signal: Signal, today: Sequence[Bar], st: StateAt) -> list[Decision]:
        from src.orchestrator.loop import Decision

        book = self.book
        assert book is not None
        key = (signal.symbol, signal.playbook)
        if signal.symbol in book.taken or signal.symbol in book.open or key in book.seen:
            return []  # one trade a stock a day; each playbook weighs a stock once a day
        book.seen.add(key)
        settings = get_settings()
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

        # 2. the exit plan
        try:
            plan = exit_plan.plan_exit(
                signal.price,
                side=signal.side,
                tick=TICK,
                stop_rule="price",
                stop_param=signal.stop,
                target_param=settings.orchestrator_target_r,
                entry_time=now.time(),
                flat_by=NSE_FLAT_BY,
            )
        except exit_plan.PlanError as exc:
            say("exit_plan", "skipped", f"No plan: {exc}", "market-analyst")
            return out
        say(
            "exit_plan",
            "set",
            f"Stop {_rs(plan.stop)} ({signal.stop_label}), target {_rs(plan.target)} "
            f"({plan.target_r:g}R), out by {clock12(NSE_FLAT_BY)} either way.",
            "market-analyst",
            entry=plan.entry,
            stop=plan.stop,
            target=plan.target,
            r=plan.target_r,
        )

        # 3. the odds
        q0 = max(1, int(settings.orchestrator_max_loss_per_trade // max(plan.risk, TICK)))
        cost_per_unit = round_trip_costs(plan.entry, q0, signal.side) / q0
        tm_plan = timemachine.TradePlan(
            signal.symbol,
            signal.side,
            book.day,
            plan.entry,
            plan.stop,
            plan.target,
            entry_slot=entry_slot(now),
            setup=signal.playbook,
            stop_rule="or_mid" if signal.playbook == "orb" else "pct",
        )
        try:
            doc = await asyncio.to_thread(
                timemachine.run,
                [*book.history.get(signal.symbol, []), *aggregate(today, NSE)],
                tm_plan,
                market=NSE,
                tick=TICK,
                replays=REPLAYS,
                until=NSE_FLAT_BY,
                cost_per_unit=cost_per_unit,
            )
        except timemachine.TimeMachineError as exc:
            say("odds", "skipped", f"No odds, so no trade: {exc}.", "backtesting-agent")
            return out
        mc = doc["mc"]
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
        if edge < settings.orchestrator_min_edge:
            say(
                "odds",
                "skipped",
                f"{words} Under the {settings.orchestrator_min_edge:+g}-point minimum: skipped.",
                "backtesting-agent",
                **odds,
            )
            return out
        say("odds", "pass", words, "backtesting-agent", **odds)

        # 4. the size
        capital = settings.orchestrator_capital
        committed = sum(o.entry * o.quantity for o in book.open.values())
        limits = budget.BudgetLimits(
            budget=capital,
            max_loss_per_trade=settings.orchestrator_max_loss_per_trade,
            max_position_pct=10.0,
            min_reward_risk=settings.orchestrator_target_r * 0.99,
        )
        try:
            size = budget.size_trade(
                signal.symbol,
                signal.side,
                plan.entry,
                plan.stop,
                plan.target,
                limits,
                tick=TICK,
                cash=capital + book.realized_net - committed,
                cost_per_unit=cost_per_unit,
            )
        except budget.SizeError as exc:
            say("size", "skipped", f"Not sized: {exc}", "portfolio-manager-agent")
            return out
        if not size.ok:
            say("size", "skipped", f"Not sized: {size.refusal}", "portfolio-manager-agent")
            return out
        say(
            "size",
            "pass",
            f"{size.quantity} shares ({_rs0(size.value)}), bound by the {size.bound_by}: "
            f"{_rs0(size.max_loss_with_costs)} at the stop with costs.",
            "portfolio-manager-agent",
            quantity=size.quantity,
            value=size.value,
            max_loss=size.max_loss_with_costs,
            bound_by=size.bound_by,
        )

        # 5. the day-trading risk budget
        order = risk_budget.ProposedOrder(
            signal.symbol,
            signal.side,
            size.quantity,
            stop=plan.stop,
            target=plan.target,
            plan_entry=plan.entry,
            stop_at_broker=False,
        )
        verdict = risk_budget.check(
            [order],
            risk_budget.RiskLimits(
                max_loss_per_trade=settings.orchestrator_max_loss_per_trade * 1.0001,
                max_daily_loss=settings.orchestrator_max_daily_loss,
                max_trades_per_day=settings.orchestrator_max_trades_per_day,
                max_orders_per_day=settings.orchestrator_max_trades_per_day * 2,
                min_reward_risk=settings.orchestrator_target_r * 0.99,
                max_position_pct=None,
                allow_short=settings.orchestrator_allow_short == "on",
            ),
            cash=capital + book.realized_net - committed,
            holdings={
                o.symbol: risk_budget.Holding(
                    o.quantity if o.side == "buy" else -o.quantity, o.entry * o.quantity
                )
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

        # 6. the risk gate (a real day only)
        if self.mode != "replay":
            blocked = await self._gate(
                signal.symbol, signal.side, size.quantity, plan.entry, capital
            )
            if blocked:
                say("risk", "blocked", f"The risk gate refused it: {blocked}", "risk-manager")
                return out

        # 7. the paper fill
        entry_costs = compute_leg_costs(
            turnover=plan.entry * size.quantity, is_buy=signal.side == "buy", is_delivery=False
        ).total
        row_id = uuid.uuid4()
        async with self.session_factory() as db:
            db.add(
                OrchestratorTrade(
                    id=row_id,
                    day=book.day,
                    mode=self.mode,
                    run_id=self.run_id,
                    playbook=signal.playbook,
                    symbol=signal.symbol,
                    side=signal.side,
                    quantity=size.quantity,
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
                        "max_loss": size.max_loss_with_costs,
                    },
                )
            )
            await db.commit()
        book.taken.add(signal.symbol)
        book.open[signal.symbol] = Open(
            row_id,
            signal.symbol,
            signal.playbook,
            signal.side,
            size.quantity,
            plan.entry,
            plan.stop,
            plan.target,
            NSE_FLAT_BY,
            size.max_loss_with_costs,
            entry_costs,
            checked_through=now,
        )
        book.placed.append(
            risk_budget.PlacedToday(signal.symbol, signal.side, "entry", size.max_loss_with_costs)
        )
        verb = "Bought" if signal.side == "buy" else "Sold short"
        say(
            "order",
            "filled",
            f"{verb} {size.quantity} {signal.symbol} at {_rs(plan.entry)} on paper ({label}): stop "
            f"{_rs(plan.stop)}, target {_rs(plan.target)}, out by {clock12(NSE_FLAT_BY)}. Costs so "
            f"far {_rs(entry_costs)}.",
            "execution-agent",
            trade_id=str(row_id),
            quantity=size.quantity,
            price=plan.entry,
        )
        return out

    async def _gate(
        self,
        symbol: str,
        side: str,
        quantity: int,
        price: float,
        capital: float,
        *,
        stop_exit: bool = False,
    ) -> str | None:
        """The risk gate's answer: None when it passes, the reason when it refuses."""
        from src.orchestration.kill_switch import KillSwitchTrippedError
        from src.orchestration.risk_gate import OrderIntentRejectedError, create_order_intent

        try:
            async with self.session_factory() as db:
                await create_order_intent(
                    db,
                    mode="paper",
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    proposed_price=price,
                    reference_price=price,
                    proposed_position_value=price * quantity,
                    portfolio_value=capital,
                    regulatory_provider=_REGULATORY,
                    stop_loss_exit=stop_exit,
                )
        except KillSwitchTrippedError:
            return "the paper kill switch is tripped"
        except OrderIntentRejectedError as exc:
            return "; ".join(getattr(exc, "reasons", []) or [str(exc)])
        return None

    # ---- open trades, each minute

    async def manage(self, source: Any, now: datetime, st: StateAt) -> list[Decision]:
        from src.orchestrator.loop import Decision

        book = self.book
        if book is None or not book.open:
            return []
        out: list[Decision] = []
        for symbol, trade in list(book.open.items()):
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
                end = bar.start + timedelta(minutes=1)
                mark = bar.close
                long = trade.side == "buy"
                if (bar.low <= trade.stop) if long else (bar.high >= trade.stop):
                    gap = bar.open < trade.stop if long else bar.open > trade.stop
                    exit_price, reason = (bar.open if gap else trade.stop), "stop"
                elif (bar.high >= trade.target) if long else (bar.low <= trade.target):
                    gap = bar.open > trade.target if long else bar.open < trade.target
                    exit_price, reason = (bar.open if gap else trade.target), "target"
                elif end >= flat_at:
                    exit_price, reason = bar.close, "flat_by"
                if exit_price is not None:
                    exit_at = end
                    break
            if exit_price is None:
                if bars:
                    trade.checked_through = bars[-1].start + timedelta(minutes=1)
                    await self._mark(trade, mark, trade.checked_through)
                continue
            if self.mode != "replay":
                held = await self._gate(
                    symbol,
                    "sell" if trade.side == "buy" else "buy",
                    trade.quantity,
                    exit_price,
                    get_settings().orchestrator_capital,
                    stop_exit=reason == "stop",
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
            out.append(await self._close(trade, exit_price, exit_at, reason, st))
        return out

    async def close_all(self, source: Any, now: datetime, st: StateAt) -> list[Decision]:
        """Anything still open after the session (a feed that stopped early), closed at its last
        price."""
        book = self.book
        if book is None:
            return []
        out = []
        for symbol, trade in list(book.open.items()):
            bars = source.minute_bars(book.day, symbol, now)
            price = bars[-1].close if bars else trade.entry
            out.append(await self._close(trade, price, now, "session_end", st))
        return out

    async def _mark(self, trade: Open, price: float | None, at: datetime) -> None:
        if price is None or self.mode == "replay":
            return
        async with self.session_factory() as db:
            row = await db.get(OrchestratorTrade, trade.id)
            if row is not None:
                row.mark_price, row.mark_at = price, at.replace(tzinfo=IST)
                await db.commit()

    async def _close(
        self, trade: Open, price: float, at: datetime, reason: str, st: StateAt
    ) -> Decision:
        from src.orchestrator.loop import Decision

        book = self.book
        assert book is not None
        sign = 1 if trade.side == "buy" else -1
        gross = (price - trade.entry) * trade.quantity * sign
        exit_costs = compute_leg_costs(
            turnover=price * trade.quantity, is_buy=trade.side != "buy", is_delivery=False
        ).total
        costs = trade.entry_costs + exit_costs
        net = gross - costs
        async with self.session_factory() as db:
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
                await db.commit()
        del book.open[trade.symbol]
        book.realized_net += net
        book.trades += 1
        book.wins += int(net > 0)
        book.placed.append(
            risk_budget.PlacedToday(trade.symbol, "sell" if trade.side == "buy" else "buy", "exit")
        )
        words = {
            "stop": "at its stop",
            "target": "at its target",
            "flat_by": f"at {clock12(trade.flat_by)}, its flat-by time",
            "session_end": "at the end of the session",
        }[reason]
        verb = "Sold" if trade.side == "buy" else "Bought back"
        return Decision(
            at,
            st.state,
            "exit",
            reason,
            f"{verb} {trade.quantity} {trade.symbol} at {_rs(price)} {words}: {_rs0(gross)} "
            f"before costs, {_rs0(net)} after {_rs(costs)} of costs.",
            agent="execution-agent",
            symbol=trade.symbol,
            playbook=trade.playbook,
            details={
                "trade_id": str(trade.id),
                "price": price,
                "gross": round(gross, 2),
                "costs": round(costs, 2),
                "net": round(net, 2),
                "reason": reason,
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


async def paper_account(db: AsyncSession) -> tuple[float, float, list[OrchestratorTrade]]:
    """The playbooks' paper account for the kill switch (src.orchestration.equity): its capital
    (once it has traded on paper at all), what it has realized after costs, and its open trades."""
    rows = (
        (await db.execute(select(OrchestratorTrade).where(OrchestratorTrade.mode == "paper")))
        .scalars()
        .all()
    )
    if not rows:
        return 0.0, 0.0, []
    realized = sum((r.net_pnl or 0.0) for r in rows if r.status == "closed")
    return get_settings().orchestrator_capital, realized, [r for r in rows if r.status == "open"]
