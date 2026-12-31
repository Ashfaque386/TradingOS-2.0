"""The orchestrator's loop: one `tick` every few seconds, live or in a replay.

Each tick works out the day's state (src.orchestrator.states). Off, it only keeps the clock for
the status. On, it writes a decision when the state changes; during the session it runs the
watch step once a minute (src.orchestrator.watch); after the close it writes the day's summary.
With the playbooks on (src.orchestrator.trading), the same minute also manages the open paper
trades and takes each new signal through day-trader-skill's steps: exit plan, odds, size, risk
budget, risk gate, order.

A replay drives the same `tick` with a recorded session's clock and bars, so what it writes is
what the live loop would have written that day.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.session_clock import SessionWindow, sessions_on
from src.engine.daytrade import timemachine
from src.engine.daytrade.derivatives import INDICES
from src.engine.daytrade.market import NSE, NSE_FLAT_BY, Bar, Market, clock12
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestrator.playbooks import orb_signal, structure_signals
from src.orchestrator.sources import IST, BarSource
from src.orchestrator.states import LABELS, DayState, StateAt, phases, state_at
from src.orchestrator.trading import Limits, Trader, past_sessions
from src.orchestrator.watch import WatchDay, choose, look, range_end

logger = structlog.get_logger(__name__)

SessionsFn = Callable[[date], Sequence[SessionWindow]]
LOOKAHEAD_DAYS = 14
# A breakout is traded only when it is seen within this of its bar's close: a Screener started
# mid-day finds the morning's breakouts in the candles it loads, long after their moment.
STALE_SIGNAL = timedelta(minutes=2)
SPARE_NAMES = 10  # how many more names are looked at when some chosen ones lack past sessions


@dataclass(frozen=True, slots=True)
class Decision:
    at: datetime  # IST, naive
    state: DayState
    step: str
    verdict: str
    reason: str
    agent: str | None = None
    symbol: str | None = None
    playbook: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def _money(x: float) -> str:
    return f"{x:,.2f}"


def _crore(x: float) -> str:
    return f"₹{x / 1e7:,.1f} crore"


class Orchestrator:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        source: BarSource,
        *,
        mode: str = "paper",
        run_id: uuid.UUID | None = None,
        sessions: SessionsFn = sessions_on,
        watch_count: Callable[[], int] = lambda: 10,
        playbooks: Callable[[], bool] = lambda: False,
        market: Market = NSE,
        overrides: dict[str, Any] | None = None,
        trader: Trader | None = None,
        record: bool = True,
    ) -> None:
        """`trader`: a stand-in (the research's setup collector). `record` False: the decisions
        are returned, not written (a study's days)."""
        self.session_factory = session_factory
        self.source = source
        self.mode = mode
        self.run_id = run_id
        self.sessions = sessions
        self.watch_count = watch_count
        self.playbooks = playbooks
        self.market = market
        self.trader = trader or Trader(
            session_factory, mode=mode, run_id=run_id, overrides=overrides
        )
        self.record = record
        self._state: DayState | None = None
        self._watch: WatchDay | None = None
        self._watched_minute: datetime | None = None
        self._no_bars_said: date | None = None
        self._flat_by_said: date | None = None
        self._loading_said: date | None = None
        self._summarised: date | None = None
        self.status: dict[str, Any] = {}

    # ---- the clock

    def next_session(self, now: datetime) -> SessionWindow | None:
        """The first session that opens after `now`, within the next two weeks."""
        for offset in range(LOOKAHEAD_DAYS + 1):
            day = now.date() + timedelta(days=offset)
            for s in self.sessions(day):
                if datetime.combine(day, s.opens) > now:
                    return s
        return None

    def _state_reason(self, now: datetime, st: StateAt) -> str:
        s = st.session
        closes = clock12(s.closes) if s else ""
        if st.state == DayState.PRE_OPEN and s:
            return (
                f"Pre-open: the session opens at {clock12(s.opens)}. The stocks to watch are "
                f"chosen at {clock12(range_end(now.date(), self.market).time())}, once the "
                "15-minute opening range is set."
            )
        if st.state == DayState.OPEN and st.until:
            name = f" ({s.name})" if s and s.name else ""
            return (
                f"The session{name} is open until {closes}; new entries until "
                f"{clock12(st.until.time())}."
            )
        if st.state == DayState.WIND_DOWN:
            return f"No new entries from now; open trades are managed until the close at {closes}."
        if st.state == DayState.POST:
            return f"The session closed at {closes}. The day's summary follows."
        nxt = self.next_session(now)
        if nxt is None:
            return "The market is shut, and no session is known in the next two weeks."
        when = "today" if nxt.day == now.date() else f"{nxt.day:%A} {nxt.day.day} {nxt.day:%B}"
        return f"The market is shut. The next session opens {when} at {clock12(nxt.opens)}."

    # ---- the tick

    async def tick(self, now: datetime, *, enabled: bool) -> list[Decision]:
        """One step of the loop at `now` (IST, naive). Writes and returns its decisions."""
        st = state_at(now, self.sessions(now.date()))
        out: list[Decision] = []
        if enabled:
            if st.state != self._state:
                reason = self._state_reason(now, st)
                out.append(
                    Decision(
                        now, st.state, "state", st.state.value,
                        ("On. " if self._state is None else "") + reason,
                        agent="scheduler-agent",
                        details={"since": _iso(st.since), "until": _iso(st.until)},
                    )
                )  # fmt: skip
                self._state = st.state
            if self._watch is None or self._watch.day != now.date():
                self._watch = WatchDay(now.date())
            minute = now.replace(second=0, microsecond=0)
            if st.state in (DayState.OPEN, DayState.WIND_DOWN) and minute != self._watched_minute:
                self._watched_minute = minute
                out += await self._watch_step(now, st)
            elif st.state in (DayState.OPEN, DayState.WIND_DOWN) and self._trading_today(
                now.date()
            ):
                out += await self.trader.settle(now, st)  # live: the broker's answers, in seconds
            if st.state == DayState.POST and self._summarised != now.date():
                self._summarised = now.date()
                if self._trading_today(now.date()):
                    out += await self.trader.close_all(self.source, now, st)
                if self._watch.chosen:
                    out.append(self._summary(now, st))
        else:
            self._state = None
        if out and self.record:
            await self._write(out)
        self._update_status(now, st, enabled)
        return out

    def _trading_today(self, day: date) -> bool:
        return self.trader.book is not None and self.trader.book.day == day

    async def _start_trading(
        self, day: date, symbols: Sequence[str], held: dict[str, list[Bar]] | None = None
    ) -> None:
        from sqlalchemy import select

        from src.data.nse_lists import lists_for
        from src.models.fo_underlying import FoUnderlying

        async with self.session_factory() as db:
            lists = await lists_for(db, day)
            lots = {
                symbol: lot
                for symbol, lot in (
                    await db.execute(select(FoUnderlying.symbol, FoUnderlying.lot_size))
                ).all()
                if lot
            }
        self.trader.mode, self.trader.run_id = self.mode, self.run_id
        self.trader.start_day(day, lists, lots)
        await self.trader.load_history(self.source, symbols, held)
        await self.trader.resume()  # a restart mid-day: today's open paper trades, managed again

    async def _watch_step(self, now: datetime, st: StateAt) -> list[Decision]:
        w = self._watch
        assert w is not None  # set by tick
        out: list[Decision] = []
        if now < range_end(w.day, self.market):
            return out
        if not w.chosen:
            ready = getattr(self.source, "ready", None)
            if ready is not None and not ready(w.day):
                if self._loading_said != w.day:
                    self._loading_said = w.day
                    out.append(
                        Decision(
                            now, st.state, "watchlist", "loading",
                            "The minute Screener is still loading today's minutes for every stock; "
                            "the stocks are chosen once it has them all.",
                            agent="screener-agent", details={"source": self.source.name},
                        )
                    )  # fmt: skip
                return out
            dear = await self._too_dear(w.day)
            short, held = await self._too_new(w.day, now, dear)
            why_not = {**short, **dear}
            symbols, turnover, missed = choose(
                self.source, w.day, now, self.watch_count(), self.market, why_not
            )
            missed = [s for s in missed if s not in INDICES]
            if not symbols:
                if self._no_bars_said != w.day:
                    self._no_bars_said = w.day
                    out.append(
                        Decision(
                            now, st.state, "watchlist", "no_data",
                            "No bars for today yet, so nothing to watch: the minute Screener "
                            "reads them from a connected broker (Settings > Brokers), and starts "
                            "with the orchestrator.",
                            agent="screener-agent", details={"source": self.source.name},
                        )
                    )  # fmt: skip
                return out
            # the indices, when their bars are there (their setups need futures or options)
            stocks = [s for s in symbols if s not in INDICES]  # an index is never a stock pick
            turnover = {s: v for s, v in turnover.items() if s in stocks}
            indices = [i for i in INDICES if self.source.minute_bars(w.day, i, now)]
            symbols = [*stocks, *indices]
            w.symbols, w.turnover, w.chosen = symbols, turnover, True
            if self.playbooks():
                await self._start_trading(w.day, symbols, held)
            new = [s for s in missed if s in short]
            plan = await self._plan(now, st, stocks, indices, new)
            also = f" And the indices {' and '.join(indices)}." if indices else ""
            for symbol in missed:
                why = why_not[symbol]
                also += f" {symbol} gave up its place: {why[:1].lower()}{why[1:]}."
            out.append(
                Decision(
                    now, st.state, "watchlist", "chosen",
                    f"Watching the {len(stocks)} most traded F&O stocks of the first 15 minutes: "
                    f"{', '.join(stocks)}.{also}",
                    agent="screener-agent",
                    details={"symbols": symbols, "turnover": turnover, "source": self.source.name,
                             "left_out": {s: why_not[s] for s in missed}},
                )
            )  # fmt: skip
            out.append(plan)
            out += await self._context(now, st, [*stocks, *indices])
        if w.chosen and self.playbooks() and not self._trading_today(w.day):
            await self._start_trading(w.day, w.symbols)  # the playbooks switched on mid-day
        trading = self._trading_today(w.day)
        if trading:
            out += await self.trader.manage(self.source, now, st)
            out += self._flat_by_reminder(now, st)
        entries_open = trading and st.state == DayState.OPEN
        for symbol in w.symbols:
            buy, sell = look(self.source, w.day, symbol, now, self.market)
            rng = buy.get("opening_range")
            whole = rng is not None and rng["bars"] == rng["of"]
            if rng and rng["complete"] and not whole and symbol not in w.short:
                w.short.add(symbol)
                out.append(
                    Decision(
                        now, st.state, "setup", "range_short",
                        f"{symbol}: only {rng['bars']} of the {rng['of']} five-minute bars of its "
                        "opening range are whole, so the range is not known and the opening-range "
                        "playbook leaves it out.",
                        agent="market-analyst", symbol=symbol, playbook="orb",
                        details={"opening_range": rng},
                    )
                )  # fmt: skip
            if symbol not in w.ranges and rng and rng["complete"] and whole:
                w.ranges[symbol] = rng
                out.append(
                    Decision(
                        now, st.state, "setup", "range_set",
                        f"{symbol}: opening range {_money(rng['low'])} to {_money(rng['high'])} "
                        f"({clock12(self.market.opens)} to "
                        f"{clock12(range_end(w.day, self.market).time())}).",
                        agent="market-analyst", symbol=symbol, playbook="orb",
                        details={"opening_range": rng},
                    )
                )  # fmt: skip
            if entries_open:
                minute_bars = self.source.minute_bars(w.day, symbol, now)
                # the structure scan is CPU work: off the event loop, so the API stays responsive
                buffer = Limits.resolve(self.trader.overrides).stop_buffer_atr
                found = await asyncio.to_thread(
                    structure_signals, symbol, minute_bars, buffer_atr=buffer
                )
                for signal in found:
                    out += await self.trader.consider(signal, minute_bars, st)
            if symbol in w.triggers or not whole:
                continue
            hits = [r for r in (buy, sell) if r["status"] == "triggered"]
            if not hits:
                continue
            first = min(hits, key=lambda r: r["trigger"]["bar_index"])
            t = first["trigger"]
            w.triggers[symbol] = {"side": first["side"], **t}
            way = "above" if first["side"] == "buy" else "below"
            out.append(
                Decision(
                    now, st.state, "setup", "triggered",
                    f"{symbol} closed {way} its opening range at {t['time']} "
                    f"({_money(t['price'])}, {abs(t['pct_over']):.2f}% {way} "
                    f"{_money(first['level'])}). "
                    + ("The opening-range playbook weighs it next." if entries_open
                       else "A match, not a buy: the playbooks are off, so nothing is traded."),
                    agent="market-analyst", symbol=symbol, playbook="orb",
                    details={"side": first["side"], "trigger": t, "level": first["level"]},
                )
            )  # fmt: skip
            if entries_open:
                orb = orb_signal(symbol, first)
                if orb is not None and now - orb.at > STALE_SIGNAL:
                    out.append(
                        Decision(
                            now, st.state, "signal", "stale",
                            f"{symbol}'s breakout at {clock12(orb.at.time())} was seen only at "
                            f"{clock12(now.time())} (the bars came late), so it is not traded.",
                            agent="market-analyst", symbol=symbol, playbook="orb",
                        )
                    )  # fmt: skip
                    orb = None
                if orb is not None:
                    bars = self.source.minute_bars(w.day, symbol, now)
                    out += await self.trader.consider(orb, bars, st)
        return out

    async def _too_dear(self, day: date) -> dict[str, str]:
        """The names one lot (or one share) of which is over the operator's limits, with why: they
        could be watched all day and never traded. Empty while the playbooks are off, or with no
        prices kept from the last session."""
        if not self.playbooks():
            return {}
        from src.core.config import get_settings
        from src.orchestrator import fit

        lim = Limits.resolve(self.trader.overrides)
        try:
            return await asyncio.to_thread(
                fit.left_out, Path(get_settings().data_lake_path), day, lim
            )
        except Exception:  # noqa: BLE001 - every setup is judged on its own price anyway
            logger.exception("orchestrator.fit_unavailable")
            return {}

    async def _too_new(
        self, day: date, now: datetime, dear: dict[str, str]
    ) -> tuple[dict[str, str], dict[str, list[Bar]]]:
        """The most traded names with too few past sessions for their odds, with why: a stock new to
        the F&O list took a place all day and every setup in it was refused (three of the ten, 30
        Dec 2026). And the past sessions read to find out, for the trader: they are read once.

        Only the names about to be chosen are read, then the next `SPARE_NAMES` each time some fall
        short. When two readings find nobody with enough, it is the store that is short (a new
        install), not the stocks: the choice stays as it was, and each setup says why."""
        if not self.playbooks():
            return {}, {}
        count = self.watch_count()
        short: dict[str, str] = {}
        held: dict[str, list[Bar]] = {}
        in_vain = 0
        try:
            while True:
                out = {**short, **dear}
                picked = choose(self.source, day, now, count, self.market, out)[0]
                if all(s in held for s in picked):
                    return short, held
                more = choose(self.source, day, now, count + SPARE_NAMES, self.market, out)[0]
                ask = [s for s in (more if held else picked) if s not in held]
                read = await past_sessions(self.source, day, [*ask, *INDICES] if not held else ask)
                held |= {s: read.get(s, []) for s in ask} | read
                sessions = {
                    s: timemachine.sessions_held(held[s], day, self.market, NSE_FLAT_BY)
                    for s in ask
                }
                new = {s: n for s, n in sessions.items() if n < timemachine.MIN_SESSIONS}
                in_vain += len(new) == len(ask)
                if in_vain == 2:
                    return {}, held
                for symbol, n in new.items():
                    kept = f"Only {n} full past session{'' if n == 1 else 's'}"
                    short[symbol] = (
                        f"{kept if n else 'No full past session'} of it {'is' if n < 2 else 'are'} "
                        f"kept, and its odds need {timemachine.MIN_SESSIONS}"
                    )
        except Exception:  # noqa: BLE001 - every setup is judged on its own history anyway
            logger.exception("orchestrator.history_check_unavailable")
            return {}, {}

    async def _index_plans(self, day: date) -> dict[str, str]:
        """What the setups of an index whose future is too big are traded with, in words."""
        if not self.playbooks():
            return {}
        from src.core.config import get_settings
        from src.orchestrator import fit

        lim = Limits.resolve(self.trader.overrides)
        try:
            return await asyncio.to_thread(
                fit.index_plans, Path(get_settings().data_lake_path), day, lim
            )
        except Exception:  # noqa: BLE001 - only words; every setup is judged on its own price
            logger.exception("orchestrator.fit_unavailable")
            return {}

    async def _plan(
        self,
        now: datetime,
        st: StateAt,
        stocks: Sequence[str],
        indices: Sequence[str],
        new: Sequence[str] = (),
    ) -> Decision:
        """The day's plan, in words, when the stocks are chosen: the `plan` alert's text. `new`:
        the stocks that gave up their place for want of past sessions."""
        from src.data.nse_lists import lists_for

        watched = [*stocks, *indices]
        lim = Limits.resolve(self.trader.overrides)
        if self.playbooks():
            how = {"cash": "in cash", "futures": "with futures", "options": "with options"}[
                lim.instrument
            ]
            if lim.instrument == "cash" and lim.index_instrument != "skip":
                what = {"futures": "their futures", "fits": "a future or an option, whatever fits"}
                as_what = what.get(lim.index_instrument, "option trades")
                how += f" (NIFTY and BANKNIFTY as {as_what})"
            trading = (
                f"The playbooks trade on paper {how}: at most ₹{lim.max_loss_per_trade:,.0f} a "
                f"trade, ₹{lim.max_daily_loss:,.0f} a day, {lim.max_trades_per_day} trades; no new "
                f"entry after {clock12(st.until.time()) if st.until else '2:45 PM'}, flat by "
                "3:10 PM."
            )
        else:
            trading = "The playbooks are off: setups are noted, nothing is traded."
        async with self.session_factory() as db:
            lists = await lists_for(db, now.date())
        notes = []
        for key, words in (
            ("fno_ban", "in the F&O ban period"),
            ("results", "reporting results today"),
        ):
            names = lists.get(key)
            if names is None:
                which = "F&O ban list" if key == "fno_ban" else "results calendar"
                notes.append(f"NSE's {which} for today could not be read.")
            elif hit := sorted(set(watched) & names):
                notes.append(f"{', '.join(hit)} {'is' if len(hit) == 1 else 'are'} {words}.")
        if new:
            one = len(new) == 1
            notes.append(
                f"{', '.join(new)} {'was' if one else 'were'} among the most traded, but "
                f"{'has' if one else 'have'} too few past sessions for the odds, so the next most "
                f"traded {'took its place' if one else 'took their places'}."
            )
        dear = await self._too_dear(now.date())
        instead = await self._index_plans(now.date())
        for symbol in indices:
            if symbol in dear and lim.index_instrument != "skip":
                why = dear[symbol]
                # an option's price moves enough in a day for one to fit later
                unless = " unless prices move" if lim.index_instrument == "fits" else ""
                notes.append(f"{symbol} is only watched{unless}: {why[:1].lower()}{why[1:]}.")
            elif symbol in instead:
                notes.append(instead[symbol])
        reason = " ".join([f"Watching {', '.join(watched)}.", trading, *notes])
        return Decision(
            now, st.state, "plan", "day", reason, agent="ceo-agent",
            details={"watched": watched, "playbooks": self.playbooks()},
        )  # fmt: skip

    async def _context(self, now: datetime, st: StateAt, watched: Sequence[str]) -> list[Decision]:
        """Beside the plan, in words only: a macro event on today's date (the macro agent) and the
        watched stocks that filed results since the last session (the fundamentals agent). They
        decide nothing; a guard on either would come from the research."""
        from sqlalchemy import select

        from src.data.nse_calendar import previous_nse_trading_day
        from src.models.company_fundamentals import CompanyFundamentals
        from src.models.macro import MacroEvent

        day = now.date()
        since = datetime.combine(previous_nse_trading_day(day), time(15, 30), tzinfo=IST)
        try:
            async with self.session_factory() as db:
                events = list(
                    (await db.execute(select(MacroEvent).where(MacroEvent.day == day))).scalars()
                )
                filed = sorted(
                    {
                        str(sym)
                        for sym in (
                            await db.execute(
                                select(CompanyFundamentals.symbol).where(
                                    CompanyFundamentals.symbol.in_(list(watched)),
                                    CompanyFundamentals.filed_at >= since,
                                )
                            )
                        ).scalars()
                    }
                )
        except Exception:  # noqa: BLE001 - the plan stands without its notes
            logger.warning("orchestrator.plan_context_unavailable")
            return []
        if events:
            macro = Decision(
                now, st.state, "macro", "event",
                "Today: " + "; ".join(e.title for e in events) + ". A day the market can move on "
                "the news; the playbooks trade as usual.",
                agent="macro-agent", details={"events": [e.kind for e in events]},
            )  # fmt: skip
        else:
            macro = Decision(
                now, st.state, "macro", "quiet",
                "No macro event is on file for today (Settings > Economic calendar).",
                agent="macro-agent",
            )  # fmt: skip
        if filed:
            results = Decision(
                now, st.state, "results", "filed",
                f"{', '.join(filed)} filed results since the last session: their first minutes "
                "can gap on them.",
                agent="fundamentals-agent", details={"symbols": filed},
            )  # fmt: skip
        else:
            results = Decision(
                now, st.state, "results", "none",
                "None of the watched stocks filed results since the last session.",
                agent="fundamentals-agent",
            )  # fmt: skip
        return [macro, results]

    def _flat_by_reminder(self, now: datetime, st: StateAt) -> list[Decision]:
        """Five minutes before the flat-by time, the trades it will close (once a day)."""
        open_now = self.trader.open_symbols()
        due = datetime.combine(now.date(), NSE_FLAT_BY) - timedelta(minutes=5)
        if not open_now or now < due or self._flat_by_said == now.date():
            return []
        self._flat_by_said = now.date()
        return [
            Decision(
                now, st.state, "reminder", "flat_by",
                f"{len(open_now)} paper trade{'s' if len(open_now) != 1 else ''} close at "
                f"{clock12(NSE_FLAT_BY)} unless their stop or target comes first: "
                f"{', '.join(open_now)}.",
                agent="execution-agent", details={"open": open_now},
            )
        ]  # fmt: skip

    def _summary(self, now: datetime, st: StateAt) -> Decision:
        w = self._watch
        assert w is not None
        up = sorted(s for s, t in w.triggers.items() if t["side"] == "buy")
        down = sorted(s for s, t in w.triggers.items() if t["side"] == "sell")
        quiet = sorted(set(w.symbols) - set(w.triggers))
        parts = [f"Watched {len(w.symbols)} stocks."]
        if up:
            parts.append(f"{len(up)} broke out above the opening range ({', '.join(up)}).")
        if down:
            parts.append(f"{len(down)} broke below it ({', '.join(down)}).")
        if quiet:
            parts.append(f"{len(quiet)} stayed inside it ({', '.join(quiet)}).")
        trading: dict[str, Any] = {}
        if self._trading_today(w.day):
            words, trading = self.trader.summary_words()
            parts.append(words)
        else:
            parts.append("Nothing was traded: the playbooks were off.")
        return Decision(
            now, st.state, "summary", "day",
            " ".join(parts),
            agent="scheduler-agent",
            details={"watched": w.symbols, "up": up, "down": down, "quiet": quiet, **trading},
        )  # fmt: skip

    # ---- writing and the status

    async def _write(self, decisions: Sequence[Decision]) -> None:
        async with self.session_factory() as db:
            for d in decisions:
                db.add(
                    OrchestratorDecision(
                        at=d.at.replace(tzinfo=IST),
                        day=d.at.date(),
                        mode=self.mode,
                        run_id=self.run_id,
                        state=d.state.value,
                        step=d.step,
                        verdict=d.verdict,
                        agent=d.agent,
                        symbol=d.symbol,
                        playbook=d.playbook,
                        reason=d.reason,
                        details=d.details,
                    )
                )
            await db.commit()

    def _todays_session(self, now: datetime) -> SessionWindow | None:
        """Today's session still ahead, before its pre-open (the header names it)."""
        later = [
            s for s in self.sessions(now.date()) if datetime.combine(now.date(), s.opens) > now
        ]
        return later[0] if later else None

    def _update_status(self, now: datetime, st: StateAt, enabled: bool) -> None:
        until, next_state = st.until, st.next_state
        if st.state == DayState.OFF and until is None:  # after today's last state: the next day's
            nxt = self.next_session(now)
            if nxt is not None:
                first = phases(nxt.day, self.sessions(nxt.day))[0]
                until, next_state = first.starts, first.state
        w = self._watch if self._watch and self._watch.day == now.date() else None
        self.status = {
            "enabled": enabled,
            "mode": self.mode,
            "now": now.isoformat(timespec="seconds"),
            "day": now.date().isoformat(),
            "state": st.state.value,
            "label": LABELS[st.state],
            "since": _iso(st.since),
            "until": _iso(until),
            "next_state": next_state.value if next_state else None,
            "session": _session(st.session or self._todays_session(now)),
            "source": self.source.name,
            "watching": list(w.symbols) if w else [],
            "triggered": dict(w.triggers) if w else {},
            "playbooks": self.playbooks(),
            "trading": self.trader.status() if w and self._trading_today(w.day) else None,
        }


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


def _session(s: SessionWindow | None) -> dict[str, Any] | None:
    if s is None:
        return None
    return {
        "opens": s.opens.strftime("%H:%M"),
        "closes": s.closes.strftime("%H:%M"),
        "kind": s.kind,
        "name": s.name,
    }


def regular_session(day: date) -> list[SessionWindow]:
    """The regular session alone: a recorded day was a trading day."""
    return [SessionWindow(day, time(9, 15), time(15, 30), "regular", None)]


def recorded_day_sessions(recorded: date) -> SessionsFn:
    """A replay's calendar: the recorded day was a regular trading day (it has bars); every other
    day is the NSE calendar's, so "the next session" after it is a real one."""

    def sessions(day: date) -> Sequence[SessionWindow]:
        return regular_session(day) if day == recorded else sessions_on(day)

    return sessions
