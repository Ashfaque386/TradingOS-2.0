"""Does the Screener predict anything? The measurements of the validation plan
(docs/orderblock-analysis.md 2.12), as pure functions over replayed minutes.

- **Forward return**: from the close of the bar a stock was scored at to the close `h` minutes
  later in the same session, in daily ATRs, signed by the direction the score gave (`d`). Only the
  bars after the scored one are read, and nothing about them reaches the score: the replay hands
  the score the bars up to its minute (the no-look-ahead rule, tested).
- **Rank IC**: Spearman's rank correlation, across the stocks scored at one minute, between a
  measure (the total score or one of its five components) and the signed forward return. A day's
  IC is the mean of its minutes' ICs; the result is the mean over days, with a t statistic over
  days (minutes within a day overlap and are not independent; days nearly are).
- **Chop gate**: among stocks with a direction, the signed forward return of those the gate keeps
  (efficiency ratio at or above the threshold) against those it drops, for a range of thresholds;
  a threshold is picked on the first two thirds of the sessions and checked on the rest.
- **Event studies**: after an order block's first test, and after a liquidity sweep, does price go
  half a 1-minute ATR the expected way before it goes past the stop the setup implies? The same
  race is run from baselines (a random zone of the same width at the same bar; the same distances
  from a random bar of the same session), so a hit rate is read against what chance gives.

The score's weights and thresholds were set before any of this data was seen (params.py), so every
IC here is out of sample for them; only the chop threshold is chosen from data, on the first part.
Nothing here changes a weight: that is a separate, documented decision (V2).
"""

import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from src.engine.screener.bar_builder import SESSION_MINUTES, session_minute
from src.engine.screener.bars import Bar
from src.engine.screener.liquidity import LiquidityLevel
from src.engine.screener.order_blocks import OrderBlock
from src.engine.screener.params import OPENING_RANGE_BARS
from src.engine.screener.score import ScoreState

HORIZONS = (15, 30)  # minutes ahead
MIN_CROSS_SECTION = 10  # stocks scored at one minute before its IC counts
EVENT_MOVE_ATR = 0.5  # the move an event study waits for, in 1-minute ATRs
TRAIN_SHARE = 2 / 3  # the first 40 of 60 sessions choose the chop threshold
GATE_THRESHOLDS = tuple(round(0.05 * i, 2) for i in range(1, 13))  # 0.05 .. 0.60
GATE_MIN_GROUP_SHARE = 0.05  # each side of a threshold needs this share of the stocks
BASELINE_DRAWS = 10  # random baseline races per event
COMPONENTS = ("oi", "momentum", "price_action", "volume", "volatility")

Outcome = Literal["hit", "miss", "open"]


# ---- forward returns ----


def forward_return(
    bars: Sequence[Bar], t: int, minutes: int, daily_atr: float | None
) -> float | None:
    """(close h minutes after bar t's minute) - (close of bar t), over the daily ATR. The close h
    minutes on is that of the last bar at or before then (a minute without a trade keeps its
    price). None without a daily ATR, when the session ends first, or when the bars stop before
    then (a halted stock: its later price is not known)."""
    if daily_atr is None or daily_atr <= 0 or not 0 <= t < len(bars):
        return None
    target = bars[t].ts + timedelta(minutes=minutes)
    if session_minute(target) >= SESSION_MINUTES or bars[-1].ts < target:
        return None
    later = bars[t].close
    for bar in bars[t + 1 :]:
        if bar.ts > target:
            break
        later = bar.close
    return (later - bars[t].close) / daily_atr


@dataclass(frozen=True, slots=True)
class Observation:
    """One stock scored at one minute, and what happened next."""

    day: date
    symbol: str
    t: int  # the bar scored at; the score saw bars 0..t
    state: ScoreState
    direction: int
    score: int | None
    components: tuple[float | None, ...]  # in COMPONENTS order (tuples: a run holds ~10^6)
    efficiency_ratio: float | None
    forward: tuple[float | None, ...]  # in HORIZONS order, in daily ATRs, unsigned

    def signed(self, horizon: int) -> float | None:
        value = self.forward[HORIZONS.index(horizon)]
        return None if value is None or self.direction == 0 else self.direction * value


# ---- rank correlation ----


def average_ranks(values: Sequence[float]) -> list[float]:
    """1-based ranks, ties sharing the mean of the ranks they span."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Spearman's rank correlation (Pearson's on average ranks). None with fewer than 3 pairs or
    when either side does not vary."""
    if len(xs) != len(ys):
        raise ValueError("spearman needs pairs")
    if len(xs) < 3:
        return None
    rx, ry = average_ranks(xs), average_ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx == 0 or syy == 0:
        return None
    return sxy / math.sqrt(sxx * syy)


Measure = Callable[[Observation], float | None]


def total_score(o: Observation) -> float | None:
    return None if o.score is None else float(o.score)


def component(name: str) -> Measure:
    index = COMPONENTS.index(name)

    def measure(o: Observation) -> float | None:
        return o.components[index]

    return measure


def daily_ics(
    observations: Iterable[Observation],
    measure: Measure,
    horizon: int,
    *,
    min_cross_section: int = MIN_CROSS_SECTION,
) -> dict[date, float]:
    """Each day's mean cross-sectional IC, over the stocks the score ranked (state "scored") at
    each minute that had at least `min_cross_section` of them with both values."""
    minutes: dict[tuple[date, int], list[tuple[float, float]]] = defaultdict(list)
    for o in observations:
        if o.state != "scored":
            continue
        x, y = measure(o), o.signed(horizon)
        if x is not None and y is not None:
            minutes[(o.day, o.t)].append((x, y))
    per_day: dict[date, list[float]] = defaultdict(list)
    for (day, _), pairs in minutes.items():
        if len(pairs) < min_cross_section:
            continue
        ic = spearman([p[0] for p in pairs], [p[1] for p in pairs])
        if ic is not None:
            per_day[day].append(ic)
    return {day: statistics.fmean(ics) for day, ics in sorted(per_day.items())}


@dataclass(frozen=True, slots=True)
class IcSummary:
    days: int
    mean: float | None
    sd: float | None
    t_stat: float | None  # mean / (sd / sqrt(days)); None with fewer than 2 days or no spread
    positive_share: float | None

    @staticmethod
    def of(values: Iterable[float]) -> "IcSummary":
        xs = list(values)
        if not xs:
            return IcSummary(0, None, None, None, None)
        mean = statistics.fmean(xs)
        positive = sum(1 for x in xs if x > 0) / len(xs)
        if len(xs) < 2:
            return IcSummary(1, mean, None, None, positive)
        sd = statistics.stdev(xs)
        t_stat = mean / (sd / math.sqrt(len(xs))) if sd > 0 else None
        return IcSummary(len(xs), mean, sd, t_stat, positive)


def by_month(daily: dict[date, float]) -> dict[str, IcSummary]:
    months: dict[str, list[float]] = defaultdict(list)
    for day, value in daily.items():
        months[f"{day:%Y-%m}"].append(value)
    return {month: IcSummary.of(values) for month, values in sorted(months.items())}


def split_days(
    days: Iterable[date], train_share: float = TRAIN_SHARE
) -> tuple[set[date], set[date]]:
    """The first `train_share` of the sessions (by date), and the rest."""
    ordered = sorted(set(days))
    cut = math.floor(len(ordered) * train_share)
    return set(ordered[:cut]), set(ordered[cut:])


# ---- the direction alone ----


@dataclass(frozen=True, slots=True)
class Rate:
    hits: int
    total: int

    @property
    def value(self) -> float | None:
        return self.hits / self.total if self.total else None

    @property
    def interval(self) -> tuple[float, float] | None:
        """Wilson's 95% score interval (Wilson, 1927): sound near 0 and 1 and for small counts."""
        if not self.total:
            return None
        z, n, p = 1.96, self.total, self.hits / self.total
        centre = (p + z * z / (2 * n)) / (1 + z * z / n)
        half = z / (1 + z * z / n) * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
        return max(0.0, centre - half), min(1.0, centre + half)


def direction_hits(observations: Iterable[Observation], horizon: int) -> Rate:
    """Of the stocks the score ranked, the share that moved the way it said (a flat price is left
    out: it went neither way)."""
    hits = total = 0
    for o in observations:
        if o.state != "scored":
            continue
        y = o.signed(horizon)
        if y is None or y == 0:
            continue
        total += 1
        hits += y > 0
    return Rate(hits, total)


# ---- the chop gate ----


@dataclass(frozen=True, slots=True)
class GateRow:
    threshold: float
    kept: int
    dropped: int
    kept_mean: float | None  # mean signed forward return, daily ATRs
    dropped_mean: float | None
    kept_abs: float | None  # mean size of the move, either way: how much the stock moved
    dropped_abs: float | None

    @property
    def spread(self) -> float | None:
        if self.kept_mean is None or self.dropped_mean is None:
            return None
        return self.kept_mean - self.dropped_mean


def _gate_population(
    observations: Iterable[Observation], horizon: int
) -> list[tuple[float, float]]:
    """(efficiency ratio, signed forward return) of every stock with a direction past warm-up."""
    out = []
    for o in observations:
        if o.direction == 0 or o.efficiency_ratio is None or o.state == "warming_up":
            continue
        y = o.signed(horizon)
        if y is not None:
            out.append((o.efficiency_ratio, y))
    return out


def _mean(xs: list[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def gate_rows(
    observations: Iterable[Observation],
    horizon: int,
    thresholds: Sequence[float] = GATE_THRESHOLDS,
) -> list[GateRow]:
    population = _gate_population(observations, horizon)
    rows = []
    for threshold in thresholds:
        kept = [y for er, y in population if er >= threshold]
        dropped = [y for er, y in population if er < threshold]
        rows.append(
            GateRow(
                threshold,
                len(kept),
                len(dropped),
                _mean(kept),
                _mean(dropped),
                _mean([abs(y) for y in kept]),
                _mean([abs(y) for y in dropped]),
            )
        )
    return rows


def tune_gate(
    rows: Sequence[GateRow], min_group_share: float = GATE_MIN_GROUP_SHARE
) -> float | None:
    """The threshold whose kept stocks follow through best against the dropped ones (the largest
    spread), among those leaving at least `min_group_share` of the stocks on each side. The lower
    threshold wins a tie (it drops less). None when no threshold qualifies."""
    best: GateRow | None = None
    for row in rows:
        total = row.kept + row.dropped
        if not total or row.spread is None:
            continue
        if min(row.kept, row.dropped) < min_group_share * total:
            continue
        if best is None or row.spread > (best.spread or 0.0):
            best = row
    return None if best is None else best.threshold


# ---- event studies ----


def race(bars: Sequence[Bar], start: int, direction: int, target: float, stop: float) -> Outcome:
    """From bar `start` on: "hit" when price reaches `target` first, "miss" when it trades beyond
    `stop` first, "open" when the session ends with neither. A bar that does both is a miss (the
    order inside a minute is not known; the cautious reading)."""
    for bar in bars[start:]:
        if direction == 1:
            missed, hit = bar.low < stop, bar.high >= target
        else:
            missed, hit = bar.high > stop, bar.low <= target
        if missed:
            return "miss"
        if hit:
            return "hit"
    return "open"


@dataclass(frozen=True, slots=True)
class EventResult:
    kind: str  # "order_block" or "sweep"
    day: date
    symbol: str
    index: int  # the bar the race starts after
    direction: int
    outcome: Outcome
    same_time: tuple[Outcome, ...] = ()  # random zone of the same width, same bar (order blocks)
    random_time: tuple[Outcome, ...] = ()  # same distances, random bar of the same session


def _random_time(
    bars: Sequence[Bar],
    atr: Sequence[float | None],
    direction: int,
    up_atr: float,
    down_atr: float,
    rng: random.Random,
    draws: int,
) -> tuple[Outcome, ...]:
    """The same race, with the same distances in 1-minute ATRs, from random bars of the session
    (after the opening range, with at least one bar after them)."""
    eligible = [i for i in range(OPENING_RANGE_BARS, len(bars) - 1) if atr[i]]
    if not eligible:
        return ()
    out = []
    for _ in range(draws):
        i = rng.choice(eligible)
        a = atr[i] or 0.0
        close = bars[i].close
        out.append(
            race(
                bars,
                i + 1,
                direction,
                close + direction * up_atr * a,
                close - direction * down_atr * a,
            )
        )
    return tuple(out)


def order_block_events(
    day: date,
    symbol: str,
    bars: Sequence[Bar],
    atr: Sequence[float | None],
    blocks: Iterable[OrderBlock],
    rng: random.Random,
    *,
    move_atr: float = EVENT_MOVE_ATR,
    draws: int = BASELINE_DRAWS,
) -> list[EventResult]:
    """Each block's first test (analysis 2.3): from the close of the testing bar, does price go
    `move_atr` 1-minute ATRs the block's way before it goes `move_atr` past the block's far edge?"""
    out = []
    for block in blocks:
        k = block.tested_at
        if k is None or k >= len(bars) - 1 or not atr[k]:
            continue
        a, d, close = atr[k] or 0.0, block.direction, bars[k].close
        far = block.bottom if d == 1 else block.top
        stop = far - d * move_atr * a
        target = close + d * move_atr * a
        width = block.top - block.bottom
        same_time = []
        for _ in range(draws):
            near = rng.uniform(bars[k].low, bars[k].high)  # a zone the same bar trades into
            random_stop = near - d * width - d * move_atr * a
            same_time.append(race(bars, k + 1, d, target, random_stop))
        down_atr = d * (close - stop) / a
        out.append(
            EventResult(
                "order_block",
                day,
                symbol,
                k,
                d,
                race(bars, k + 1, d, target, stop),
                tuple(same_time),
                _random_time(bars, atr, d, move_atr, down_atr, rng, draws),
            )
        )
    return out


def sweep_events(
    day: date,
    symbol: str,
    bars: Sequence[Bar],
    atr: Sequence[float | None],
    levels: Iterable[LiquidityLevel],
    rng: random.Random,
    *,
    move_atr: float = EVENT_MOVE_ATR,
    draws: int = BASELINE_DRAWS,
) -> list[EventResult]:
    """Each swept level (analysis 2.5): from the close that came back inside, does price go
    `move_atr` 1-minute ATRs away from the level (down after a buy-side sweep) before it trades
    beyond the sweep's extreme?"""
    out = []
    for level in levels:
        e = level.event_at
        if level.status != "swept" or e is None or e >= len(bars) - 1 or not atr[e]:
            continue
        d = -1 if level.side == "buy" else 1  # the reversal
        start = max(level.known_at + 1, 0)
        poked = [
            i
            for i in range(start, e + 1)
            if (bars[i].high > level.top if d == -1 else bars[i].low < level.bottom)
        ]
        first = poked[0] if poked else e
        extreme = (
            max(b.high for b in bars[first : e + 1])
            if d == -1
            else min(b.low for b in bars[first : e + 1])
        )
        a, close = atr[e] or 0.0, bars[e].close
        target = close + d * move_atr * a
        down_atr = d * (close - extreme) / a
        out.append(
            EventResult(
                "sweep",
                day,
                symbol,
                e,
                d,
                race(bars, e + 1, d, target, extreme),
                (),
                _random_time(bars, atr, d, move_atr, down_atr, rng, draws),
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class EventSummary:
    events: int
    unresolved: int  # the session ended with neither
    rate: Rate  # hits among the resolved
    same_time: Rate
    random_time: Rate


def _rate(outcomes: Iterable[Outcome]) -> Rate:
    resolved = [o for o in outcomes if o != "open"]
    return Rate(sum(1 for o in resolved if o == "hit"), len(resolved))


def summarize_events(events: Sequence[EventResult]) -> EventSummary:
    return EventSummary(
        events=len(events),
        unresolved=sum(1 for e in events if e.outcome == "open"),
        rate=_rate(e.outcome for e in events),
        same_time=_rate(o for e in events for o in e.same_time),
        random_time=_rate(o for e in events for o in e.random_time),
    )


def level_counts(levels: Iterable[LiquidityLevel]) -> dict[str, dict[str, int]]:
    """Per kind of level: how many were swept, broken, still pending or never touched."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for level in levels:
        out[level.kind][level.status] += 1
    return {k: dict(v) for k, v in sorted(out.items())}
