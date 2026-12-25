"""IST-aware NSE market-hours check (Build Spec §11): gates every intraday
(Layer 2) tick-processing pass so it only acts during NSE's regular
equity/derivatives session, 09:15-15:30 IST, Monday-Friday, and -- as of
Phase 10 -- excluding real NSE trading holidays.

**Phase 10 wiring**: this used to be weekday-aware only, the same honest
gap `src.engine.backtest.freshness.previous_trading_day` used to document
for the same reason (a real exchange calendar was a Phase 10 concern).
Both now consult `src.data.nse_calendar`, which is itself an honestly
documented partial calendar (fixed-date national holidays are generated in
code; movable/lunisolar holidays come from an operator-maintained JSON
reference file that may not cover every year) -- see that module's
docstring for why exact movable-holiday dates are never fabricated in
code.

**Special sessions (gap P5, operator's decision of 2026-12-12).** A session NSE announces outside
its regular hours (Muhurat trading on Diwali, a Saturday disaster-recovery session), entered in
Settings > NSE calendar from NSE's circular, opens this clock too, at its own hours only: the paper
and live engines trade in it as in the regular session. Nothing else about an order changes: the
kill switch, the risk gate, the compliance checker, the caps and the autonomy switch do not consult
the clock and stop an order in a special session exactly as in any other. A day's sessions are
the special ones plus the regular one on an NSE trading day, the same list the Screener's session
clock uses (src.data.session_clock).
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from src.data.nse_calendar import is_nse_trading_day, special_sessions

IST = ZoneInfo("Asia/Kolkata")

MARKET_OPEN_IST = time(9, 15)
MARKET_CLOSE_IST = time(15, 30)


def _ist(now: datetime | None) -> datetime:
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(IST)


def sessions_ist(day: date) -> list[tuple[time, time]]:
    """The day's sessions, (opens, closes) in IST and in time order: the special sessions entered in
    Settings, and the regular one on an NSE trading day. Empty when the exchange does not trade."""
    windows = [(s.opens, s.closes) for s in special_sessions(day=day)]
    if is_nse_trading_day(day):
        windows.append((MARKET_OPEN_IST, MARKET_CLOSE_IST))
    return sorted(windows)


def is_market_open_ist(now: datetime | None = None) -> bool:
    """Whether a session is in progress: the regular one on a trading day, or a special session.
    `now` may be naive (assumed UTC, matching this codebase's other `datetime.now(UTC)`
    convention) or timezone-aware; always converted to IST."""
    now_ist = _ist(now)
    return any(opens <= now_ist.time() <= closes for opens, closes in sessions_ist(now_ist.date()))


def session_is_complete(now: datetime | None = None) -> bool:
    """True once today's last session has ended (a day with sessions, at or after the close of its
    last one: the regular close, or a special session's when one runs later, such as Muhurat
    trading in the evening). Until then today's daily bar is still forming: a broker's daily candle
    for today is a partial bar, and no signal may be computed from it."""
    now_ist = _ist(now)
    windows = sessions_ist(now_ist.date())
    return bool(windows) and now_ist.time() >= max(closes for _, closes in windows)


def next_market_event(now: datetime | None = None) -> datetime:
    """The next real NSE market-hours boundary (an open or a close, of the regular session or a
    special one) after `now`, in IST -- used by GET /api/v1/system/vitals's `market` block
    (Phase 17 real-world testing pass). Same naive/aware handling as `is_market_open_ist` above."""
    now_ist = _ist(now)
    today = now_ist.date()
    for opens, closes in sessions_ist(today):
        if now_ist.time() < opens:
            return datetime.combine(today, opens, tzinfo=IST)
        if now_ist.time() < closes:
            return datetime.combine(today, closes, tzinfo=IST)

    day = today + timedelta(days=1)
    while not sessions_ist(day):
        day += timedelta(days=1)
    return datetime.combine(day, sessions_ist(day)[0][0], tzinfo=IST)
