"""Where the trading day stands at a moment: the orchestrator's session states.

    PRE_OPEN   from 08:30 until the session opens: the day's plan is made
    OPEN       the session, until the last time for a new entry (14:45 by default)
    WIND_DOWN  from then to the close: no new entries; open trades are managed and flattened
    POST       from the close to 18:00: the journal, the review and the daily report
    OFF        nights, weekends and holidays: research

The day's sessions come from `src.data.session_clock.sessions_on` (the regular one on an NSE
trading day, and any special session from Settings > NSE holidays, such as Muhurat trading). A
special session is short: it has no pre-open of its own beyond the same 45 minutes, its last
quarter of an hour is the wind-down, and the POST state lasts an hour after it.

Pure: the caller passes the moment (IST, naive) and the sessions, so a replay and a test drive it
with their own clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from src.data.session_clock import SessionWindow
from src.engine.daytrade.market import NSE_NO_ENTRIES_AFTER


class DayState(StrEnum):
    PRE_OPEN = "pre_open"
    OPEN = "open"
    WIND_DOWN = "wind_down"
    POST = "post"
    OFF = "off"


LABELS = {
    DayState.PRE_OPEN: "Pre-open",
    DayState.OPEN: "Open",
    DayState.WIND_DOWN: "Wind-down",
    DayState.POST: "After the close",
    DayState.OFF: "Market shut",
}

PRE_OPEN_FROM = time(8, 30)
POST_UNTIL = time(18, 0)
SPECIAL_WIND_DOWN = timedelta(minutes=15)
SPECIAL_POST = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Phase:
    state: DayState
    starts: datetime
    ends: datetime
    session: SessionWindow | None


@dataclass(frozen=True, slots=True)
class StateAt:
    state: DayState
    since: datetime | None
    until: datetime | None  # when it changes next (None: no change known today)
    next_state: DayState | None
    session: SessionWindow | None

    @property
    def label(self) -> str:
        return LABELS[self.state]


def phases(
    day: date, sessions: Sequence[SessionWindow], *, no_entries_after: time = NSE_NO_ENTRIES_AFTER
) -> list[Phase]:
    """The day's states in time order, OFF filling the gaps between them."""
    out: list[Phase] = []
    for s in sorted(sessions, key=lambda w: w.opens):
        opens = datetime.combine(day, s.opens)
        closes = datetime.combine(day, s.closes)
        if s.kind == "regular":
            pre = datetime.combine(day, PRE_OPEN_FROM)
            cutoff = min(max(datetime.combine(day, no_entries_after), opens), closes)
            post_end = max(datetime.combine(day, POST_UNTIL), closes)
        else:
            pre = opens - timedelta(minutes=45)
            cutoff = max(closes - SPECIAL_WIND_DOWN, opens)
            post_end = closes + SPECIAL_POST
        if out and pre < out[-1].ends:  # two sessions close together: no overlap
            pre = out[-1].ends
        for state, a, b in (
            (DayState.PRE_OPEN, pre, opens),
            (DayState.OPEN, opens, cutoff),
            (DayState.WIND_DOWN, cutoff, closes),
            (DayState.POST, closes, post_end),
        ):
            if b > a:
                out.append(Phase(state, a, b, s))
    return out


def state_at(
    now: datetime,
    sessions: Sequence[SessionWindow],
    *,
    no_entries_after: time = NSE_NO_ENTRIES_AFTER,
) -> StateAt:
    """The state at `now` (IST, naive) on a day with `sessions` (that day's)."""
    day_phases = phases(now.date(), sessions, no_entries_after=no_entries_after)
    for i, p in enumerate(day_phases):
        if p.starts <= now < p.ends:
            nxt = day_phases[i + 1] if i + 1 < len(day_phases) else None
            back_to_off = nxt is None or nxt.starts > p.ends
            return StateAt(
                state=p.state,
                since=p.starts,
                until=p.ends,
                next_state=DayState.OFF if back_to_off else nxt.state,  # type: ignore[union-attr]
                session=p.session,
            )
    earlier = [p for p in day_phases if p.ends <= now]
    later = [p for p in day_phases if p.starts > now]
    return StateAt(
        state=DayState.OFF,
        since=earlier[-1].ends if earlier else None,
        until=later[0].starts if later else None,
        next_state=later[0].state if later else None,
        session=None,
    )
