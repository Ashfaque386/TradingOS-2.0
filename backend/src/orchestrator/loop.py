"""The orchestrator's loop: one `tick` every few seconds, live or in a replay.

Each tick works out the day's state (src.orchestrator.states). Off, it only keeps the clock for
the status. On, it writes a decision when the state changes; during the session it runs the
watch step once a minute (src.orchestrator.watch); after the close it writes the day's summary.
Later phases add the playbooks' steps to the same tick, in day-trader-skill's order: setup,
entry, exit plan, odds, size, risk gate, order.

A replay drives the same `tick` with a recorded session's clock and bars, so what it writes is
what the live loop would have written that day.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.data.session_clock import SessionWindow, sessions_on
from src.engine.daytrade.market import NSE, Market, clock12
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestrator.sources import IST, BarSource
from src.orchestrator.states import LABELS, DayState, StateAt, phases, state_at
from src.orchestrator.watch import WatchDay, choose, look, range_end

logger = structlog.get_logger(__name__)

SessionsFn = Callable[[date], Sequence[SessionWindow]]
LOOKAHEAD_DAYS = 14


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
        market: Market = NSE,
    ) -> None:
        self.session_factory = session_factory
        self.source = source
        self.mode = mode
        self.run_id = run_id
        self.sessions = sessions
        self.watch_count = watch_count
        self.market = market
        self._state: DayState | None = None
        self._watch: WatchDay | None = None
        self._watched_minute: datetime | None = None
        self._no_bars_said: date | None = None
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
                out += self._watch_step(now, st)
            if st.state == DayState.POST and self._summarised != now.date():
                self._summarised = now.date()
                if self._watch.chosen:
                    out.append(self._summary(now, st))
        else:
            self._state = None
        if out:
            await self._write(out)
        self._update_status(now, st, enabled)
        return out

    def _watch_step(self, now: datetime, st: StateAt) -> list[Decision]:
        w = self._watch
        assert w is not None  # set by tick
        out: list[Decision] = []
        if now < range_end(w.day, self.market):
            return out
        if not w.chosen:
            symbols, turnover = choose(self.source, w.day, now, self.watch_count(), self.market)
            if not symbols:
                if self._no_bars_said != w.day:
                    self._no_bars_said = w.day
                    out.append(
                        Decision(
                            now, st.state, "watchlist", "no_data",
                            "No bars for today, so nothing to watch: the minute Screener must be "
                            "on (Settings > Operating values) with a broker connected.",
                            agent="screener-agent", details={"source": self.source.name},
                        )
                    )  # fmt: skip
                return out
            w.symbols, w.turnover, w.chosen = symbols, turnover, True
            listed = ", ".join(symbols)
            out.append(
                Decision(
                    now, st.state, "watchlist", "chosen",
                    f"Watching the {len(symbols)} most traded F&O stocks of the first 15 minutes: "
                    f"{listed}.",
                    agent="screener-agent",
                    details={"symbols": symbols, "turnover": turnover, "source": self.source.name},
                )
            )  # fmt: skip
        for symbol in w.symbols:
            buy, sell = look(self.source, w.day, symbol, now, self.market)
            rng = buy.get("opening_range")
            if symbol not in w.ranges and rng and rng["complete"]:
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
            if symbol in w.triggers:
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
                    f"{_money(first['level'])}). A match, not a "
                    "buy: no playbook is on yet, so nothing is traded.",
                    agent="market-analyst", symbol=symbol, playbook="orb",
                    details={"side": first["side"], "trigger": t, "level": first["level"]},
                )
            )  # fmt: skip
        return out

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
        parts.append("Nothing was traded: no playbook is on yet.")
        return Decision(
            now, st.state, "summary", "day",
            " ".join(parts),
            agent="scheduler-agent",
            details={"watched": w.symbols, "up": up, "down": down, "quiet": quiet},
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
            "session": _session(st.session),
            "source": self.source.name,
            "watching": list(w.symbols) if w else [],
            "triggered": dict(w.triggers) if w else {},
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
