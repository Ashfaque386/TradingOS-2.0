"""When the exchange is in session, for the Screener (docs/orderblock-analysis.md, section 2.11).

A day's sessions are the regular one, 09:15-15:30 IST on an NSE trading day, and any special
session an administrator entered in Settings > NSE calendar from NSE's circular (Muhurat trading on
Diwali, a Saturday disaster-recovery session ...), which can fall on a holiday or a weekend.

Since 2026-12-12 (gap P5, the operator's decision) the trading layer's clock,
`src.engine.paper_trading.market_hours`, opens in the same sessions: the paper and live engines
trade in a special session too. `tests/test_nse_special_sessions.py` pins both clocks to the same
windows, and pins that every safety check still applies in a special session.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from src.data.nse_calendar import is_nse_trading_day, special_sessions
from src.engine.paper_trading.market_hours import MARKET_CLOSE_IST, MARKET_OPEN_IST

IST = ZoneInfo("Asia/Kolkata")

SessionKind = Literal["regular", "special"]


@dataclass(frozen=True, slots=True)
class SessionWindow:
    day: date
    opens: time
    closes: time
    kind: SessionKind
    name: str | None

    def contains(self, moment: time) -> bool:
        return self.opens <= moment <= self.closes


def sessions_on(day: date) -> list[SessionWindow]:
    """The day's sessions in IST, in time order; empty when the exchange does not trade."""
    windows = [
        SessionWindow(s.day, s.opens, s.closes, "special", s.name)
        for s in special_sessions(day=day)
    ]
    if is_nse_trading_day(day):
        windows.append(SessionWindow(day, MARKET_OPEN_IST, MARKET_CLOSE_IST, "regular", None))
    return sorted(windows, key=lambda window: window.opens)


def session_at(now: datetime | None = None) -> SessionWindow | None:
    """The session in progress at `now` (naive means UTC), or None outside every session."""
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now_ist = now.astimezone(IST)
    for window in sessions_on(now_ist.date()):
        if window.contains(now_ist.time()):
            return window
    return None
