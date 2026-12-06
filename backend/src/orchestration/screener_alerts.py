"""Screener alerts: the `scanner` alert level (src.notifications.types.AlertLevel.SCANNER).

After each minute's board, two kinds of alert go to the channels subscribed to `scanner`:

- **Entered the top N**: a stock that is now ranked N or better on the bullish or bearish board and
  was not on the minute before (N is the operating value `screener_alert_top_n`).
- **Reached an order block**: a stock on the watchlist (Screener > Order Block Chart, "Watch")
  whose price came back to one of its order blocks this minute (the block went from fresh to
  tested, or straight through it to mitigated).

Rules, so a channel is told what is new and is not flooded:

- The first board this process sees on a day only primes the memory: nothing is sent for what was
  already true at 09:16 or after a restart. The same for a stock's blocks the first time it is
  seen (a stock just added to the watchlist).
- Dedupe per stock: a stock entering a board's top N alerts once a day per board, a block once.
- An hourly cap (`screener_alert_hourly_cap`, any 60 minutes): alerts beyond it are not sent, and
  the alert that reaches the cap says so. Order-block alerts for watched stocks go first.
- A board built from partial data (too many stale quotes) sends nothing: its ranks are not
  reliable.

Every alert says it is analytics, not investment advice, and that nothing was traded. Nothing here
places, reads or changes an order (tests/test_screener_import_closure.py).

What was sent today and when (the dedupe keys and the hourly window) is also kept in Redis
(`screener:alerts:YYYY-MM-DD`, two days), so a restart neither repeats an alert nor resets the
cap. The rest of the memory (the last board's tops, the blocks seen) is the process's own: a
restart primes it again, as on the day's first board. Without Redis the process memory still
works on its own.
"""

import json
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.engine.screener.analyze import SymbolAnalysis
from src.engine.screener.bar_builder import IST
from src.engine.screener.order_blocks import OrderBlock
from src.models.screener_journal import ScreenerWatch
from src.notifications.dispatch import notify
from src.notifications.types import AlertLevel

logger = structlog.get_logger(__name__)

NOT_ADVICE = "Screener analytics, not investment advice. Nothing was traded."
HOUR = timedelta(hours=1)
MEMORY_KEY = "screener:alerts:{day}"
MEMORY_TTL_SECONDS = 2 * 24 * 3600
Side = Literal["bullish", "bearish"]
SIDES: tuple[Side, ...] = ("bullish", "bearish")


@dataclass(frozen=True)
class ScannerAlert:
    kind: Literal["top_n", "block_reached"]
    symbol: str
    key: tuple[Any, ...]  # the dedupe key: one alert per key per day
    title: str
    body: str
    details: dict[str, Any]


def _price(value: float) -> str:
    return f"{value:,.2f}"


def _ist_minute(as_of: str | None) -> str:
    if not as_of:
        return "this minute"
    return datetime.fromisoformat(as_of).astimezone(IST).strftime("%H:%M IST")


def block_key(block: OrderBlock) -> tuple[Any, ...]:
    """A block's identity across minutes: its side and its zone (indices shift for a block carried
    from the previous session)."""
    return (block.direction, round(block.bottom, 2), round(block.top, 2))


def _reached(block: OrderBlock) -> bool:
    return block.tested_at is not None or block.mitigated_at is not None


def top_symbols(snapshot: Mapping[str, Any], side: Side, top_n: int) -> dict[str, dict[str, Any]]:
    return {
        row["symbol"]: row for row in snapshot.get(side) or [] if (row.get("rank") or 0) <= top_n
    }


@dataclass
class ScreenerAlerter:
    """The memory between minutes, dedupe and the cap. `clock` is injectable for tests."""

    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    day: date | None = None
    top: dict[Side, set[str]] | None = None
    seen_blocks: dict[str, set[tuple[Any, ...]]] = field(default_factory=dict)
    sent_keys: set[tuple[Any, ...]] = field(default_factory=set)
    sent_at: deque[datetime] = field(default_factory=deque)
    suppressed: int = 0
    restored_day: date | None = None  # the day whose kept memory was read (once a day)

    def _new_day(self, day: date | None) -> None:
        if day != self.day:
            self.day, self.top = day, None
            self.seen_blocks, self.sent_keys = {}, set()

    def candidates(
        self,
        snapshot: Mapping[str, Any],
        analyses: Mapping[str, SymbolAnalysis],
        watched: Iterable[str],
        top_n: int,
    ) -> list[ScannerAlert]:
        """What changed since the last board, before dedupe and the cap; updates the memory."""
        day = date.fromisoformat(snapshot["day"]) if snapshot.get("day") else None
        self._new_day(day)
        if snapshot.get("partial_data"):
            return []  # nothing learnt from it either: the next full board compares with the last
        when = _ist_minute(snapshot.get("as_of"))
        alerts: list[ScannerAlert] = []

        for symbol in sorted(set(watched)):
            analysis = analyses.get(symbol)
            if analysis is None:
                continue
            reached = {block_key(b): b for b in analysis.blocks if _reached(b)}
            seen = self.seen_blocks.get(symbol)
            self.seen_blocks[symbol] = (seen or set()) | set(reached)
            if seen is None:
                continue  # first look at this stock today: prime only
            for key, block in reached.items():
                if key in seen:
                    continue
                kind = "demand" if block.direction > 0 else "supply"
                through = block.mitigated_at is not None
                zone = f"{_price(block.bottom)}-{_price(block.top)}"
                alerts.append(
                    ScannerAlert(
                        kind="block_reached",
                        symbol=symbol,
                        key=("block", symbol, *key),
                        title=f"{symbol} reached its {kind} order block",
                        body=(
                            f"At {when} the price ({_price(analysis.last_price)}) "
                            f"{'went through' if through else 'came back into'} the {kind} block "
                            f"{zone}. {NOT_ADVICE}"
                        ),
                        details={"zone": zone, "status": block.status},
                    )
                )

        current: dict[Side, dict[str, dict[str, Any]]] = {
            side: top_symbols(snapshot, side, top_n) for side in SIDES
        }
        previous, self.top = self.top, {side: set(rows) for side, rows in current.items()}
        if previous is None:
            return alerts  # the day's first board: the tops are known from now on
        for side in SIDES:
            entered = sorted(
                (row for symbol, row in current[side].items() if symbol not in previous[side]),
                key=lambda row: row["rank"],
            )
            for row in entered:
                symbol = row["symbol"]
                alerts.append(
                    ScannerAlert(
                        kind="top_n",
                        symbol=symbol,
                        key=("top_n", side, symbol),
                        title=f"{symbol} entered the {side} top {top_n}",
                        body=(
                            f"Rank {row['rank']}, score {row['score']:.0f} of 100 at {when}. "
                            f"{NOT_ADVICE}"
                        ),
                        details={"board": side, "rank": row["rank"], "score": row["score"]},
                    )
                )
        return alerts

    def dump(self) -> str:
        """What was sent today and when, for Redis."""
        return json.dumps(
            {
                "sent_keys": [list(key) for key in sorted(self.sent_keys, key=repr)],
                "sent_at": [moment.isoformat() for moment in self.sent_at],
            }
        )

    def restore(self, raw: str) -> None:
        """Adds what an earlier process sent today: those keys are not sent again, and those
        times count toward the hourly cap."""
        data = json.loads(raw)
        self.sent_keys |= {tuple(key) for key in data.get("sent_keys", [])}
        earlier = [datetime.fromisoformat(moment) for moment in data.get("sent_at", [])]
        self.sent_at = deque(sorted({*earlier, *self.sent_at}))

    def admit(self, alerts: list[ScannerAlert], cap: int) -> list[ScannerAlert]:
        """Drops what was already sent today and what is over the hourly cap. The alert that
        reaches the cap says that more will not be sent this hour."""
        now = self.clock()
        while self.sent_at and now - self.sent_at[0] >= HOUR:
            self.sent_at.popleft()
        out: list[ScannerAlert] = []
        for alert in alerts:
            if alert.key in self.sent_keys:
                continue
            if len(self.sent_at) >= cap:
                self.suppressed += 1
                logger.info("screener_alerts.capped", symbol=alert.symbol, kind=alert.kind)
                continue
            self.sent_keys.add(alert.key)
            self.sent_at.append(now)
            if len(self.sent_at) == cap:
                alert = replace(
                    alert,
                    body=f"{alert.body}\nHourly cap of {cap} Screener alerts reached: "
                    "more this hour are not sent (the boards still show them).",
                )
            out.append(alert)
        return out


_alerter: ScreenerAlerter | None = None


def get_alerter() -> ScreenerAlerter:
    global _alerter
    if _alerter is None:
        _alerter = ScreenerAlerter()
    return _alerter


def reset_alerter(alerter: ScreenerAlerter | None = None) -> None:
    global _alerter
    _alerter = alerter


async def watched_symbols(session_factory: async_sessionmaker[AsyncSession]) -> list[str]:
    async with session_factory() as db:
        return list(await db.scalars(select(ScreenerWatch.symbol)))


async def run_alerts(
    snapshot: Mapping[str, Any],
    analyses: Mapping[str, SymbolAnalysis],
    session_factory: async_sessionmaker[AsyncSession],
    *,
    alerter: ScreenerAlerter | None = None,
    redis: Any = None,
) -> list[ScannerAlert]:
    """After a minute's board: works out the alerts, then sends each to the `scanner` channels.
    Returns what was sent. A channel's failure is the dispatcher's to log; it stops nothing."""
    alerter = alerter or get_alerter()
    settings = get_settings()
    watched = await watched_symbols(session_factory)
    # Watched stocks' blocks come first: the operator asked for those by name.
    found = alerter.candidates(snapshot, analyses, watched, settings.screener_alert_top_n)
    key = MEMORY_KEY.format(day=alerter.day.isoformat()) if alerter.day else None
    if redis is not None and key and alerter.restored_day != alerter.day:
        alerter.restored_day = alerter.day
        try:
            raw = await redis.get(key)
            if raw:
                alerter.restore(raw)
        except Exception as exc:  # the process memory still dedupes on its own
            logger.warning("screener_alerts.memory_unreadable", error=str(exc))
    sent = alerter.admit(found, settings.screener_alert_hourly_cap)
    if redis is not None and key and sent:
        try:
            await redis.set(key, alerter.dump(), ex=MEMORY_TTL_SECONDS)
        except Exception as exc:  # the next process may repeat these; the cap still holds here
            logger.warning("screener_alerts.memory_not_kept", error=str(exc))
    for alert in sent:
        await notify(
            AlertLevel.SCANNER,
            title=alert.title,
            body=alert.body,
            details={"symbol": alert.symbol, **alert.details},
        )
    return sent
