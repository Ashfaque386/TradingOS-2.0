"""The Time Machine: replays a planned day trade before any money is at risk.

Ported from day-trader-skill's trader-timemachine/timemachine.py (MIT, (c) 2026 Jake
Schincariol). The algorithm, the random draws and their order, the stop-before-target rule and
the verdict thresholds are the original's, so the same plan, bars and seed give the same
numbers (tests/test_daytrade_parity.py reproduces its published TSLA run). What changed: the
session is a `Market` (NSE by default), prices round to the instrument's tick, the bars come
from the app's own data instead of Yahoo, and round-trip costs can be counted in R.

How it works:
1. The pool: only FULL sessions before the plan's day (every bar of the session present;
   half days, special sessions, gaps and the plan's own day are left out). Every bar becomes
   four ratios to the previous bar's close: open, high, low and close / previous close.
2. One replay starts at the entry. For each bar left, it picks a slot j = i + randint(-window,
   window), kept inside the session, then one past bar from pool[j], and scales it to the
   current price. The stop is checked before the target in every bar, so a bar touching both
   counts as the stop (the conservative call).
3. Outcomes: target first, stop first, or neither (still open at `until`). Green: target first,
   or on the right side of the entry at `until`. R: the target's R at the target, -1 at the
   stop, otherwise the distance from the entry at `until` over the risk. A gap through the stop
   still counts -1R; a real fill can be worse.
4. The history: the plan's own rule (an opening-range breakout with the same range, stop rule
   and target R) re-run on every one of those past sessions. That is what really happened.
5. The verdict looks only at the replays that hit a side and compares the target's share of
   them with the share that breaks even at the plan's R, 1 / (1 + R): under 5 points from it is
   a coin flip (1R) or close to break-even, 5 to 15 points leans, 15 or more is strong.

A simulation built from the instrument's own recent bars is not a prediction: results, news and
circuit limits can do what those sessions never did.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, time
from typing import Any

from src.engine.daytrade.market import (
    NSE,
    Bar,
    Market,
    Side,
    away_from_entry,
    by_slot,
    clock12,
    split_sessions,
    to_tick,
)

MIN_SESSIONS = 20
SAMPLE_PATHS = 160
BAND_PATHS = 2000
BAND_Q = (0.05, 0.25, 0.5, 0.75, 0.95)
HIST_BINS = 24
COIN_FLIP = 0.05
STRONG = 0.15
MANY_NEITHER = 0.40
DEFAULT_SEED = 19
DEFAULT_REPLAYS = 10_000

Pool = list[list[tuple[float, float, float, float]]]
Session = tuple[date, list[Bar]]


class TimeMachineError(ValueError):
    """The run cannot be made; the message says why, in plain words."""


@dataclass(frozen=True, slots=True)
class TradePlan:
    """A plan from the exit planner: the entry is the close of bar `entry_slot` that day."""

    symbol: str
    side: Side
    day: date
    entry: float
    stop: float
    target: float
    entry_slot: int
    setup: str = "orb"
    or_minutes: int = 15
    stop_rule: str = "auto"

    @property
    def long(self) -> bool:
        return self.side == "buy"

    @property
    def risk(self) -> float:
        return (self.entry - self.stop) if self.long else (self.stop - self.entry)

    @property
    def target_r(self) -> float:
        reward = (self.target - self.entry) if self.long else (self.entry - self.target)
        return round(reward / self.risk, 2)

    def check(self, market: Market) -> None:
        if self.side not in ("buy", "sell"):
            raise TimeMachineError(f"side must be buy or sell, got {self.side!r}")
        if min(self.entry, self.stop, self.target) <= 0:
            raise TimeMachineError("the entry, the stop and the target must be positive prices")
        if self.long and not self.stop < self.entry < self.target:
            raise TimeMachineError(
                f"a buy needs stop < entry < target (got stop {self.stop}, entry {self.entry}, "
                f"target {self.target})"
            )
        if not self.long and not self.target < self.entry < self.stop:
            raise TimeMachineError(
                f"a sell needs target < entry < stop (got target {self.target}, entry "
                f"{self.entry}, stop {self.stop})"
            )
        if not 0 <= self.entry_slot <= market.session_bars - 2:
            raise TimeMachineError(
                "the entry must close early enough to leave bars to replay (bar "
                f"{self.entry_slot} of {market.session_bars})"
            )
        n = self.or_minutes
        if n < market.bar_minutes or n % market.bar_minutes:
            raise TimeMachineError(
                f"the opening range must be a whole number of {market.bar_minutes}-minute bars"
            )


# ---------------------------------------------------------------- the pool and the replays


def full_sessions(
    days: Mapping[date, Mapping[int, Bar]], before: date, market: Market, n: int | None = None
) -> tuple[list[Session], list[dict[str, Any]]]:
    """Full sessions strictly before `before`, oldest first, and the short ones left out. `n` is
    how many bars from the open a session needs (all of them by default): the replays never go
    past the `until` bar, so a session kept only to 15:14 still serves a plan out by 15:10."""
    full: list[Session] = []
    short: list[dict[str, Any]] = []
    n = n or market.session_bars
    for d in sorted(days):
        if d >= before:
            continue
        s = days[d]
        if all(i in s for i in range(n)):
            full.append((d, by_slot(s, n)))
        else:
            short.append({"date": d.isoformat(), "bars": len(s)})
    return full, short


def sessions_held(bars: Iterable[Bar], day: date, market: Market, until: time) -> int:
    """How many past sessions in `bars` could be replayed for a plan on `day` that is out by
    `until`: `run` refuses a stock with fewer than `MIN_SESSIONS`."""
    n = market.slot_ending_at(until) + 1
    return len(full_sessions(split_sessions(bars, market), day, market, n)[0])


def build_pool(sessions: Sequence[Session], n: int) -> Pool:
    """pool[i] = every past session's bar i as (o, h, l, c) / bar i-1's close, in date order."""
    pool: Pool = [[] for _ in range(n)]
    for _, bars in sessions:
        for i in range(1, n):
            pc = bars[i - 1].close
            b = bars[i]
            pool[i].append((b.open / pc, b.high / pc, b.low / pc, b.close / pc))
    return pool


def pct(a: Sequence[float], q: float) -> float:
    return a[min(len(a) - 1, int(q * len(a)))]


def simulate(
    pool: Pool,
    entry: float,
    stop: float,
    target: float,
    k: int,
    last: int,
    *,
    replays: int = DEFAULT_REPLAYS,
    seed: int = DEFAULT_SEED,
    window: int = 2,
    side: Side = "buy",
    chart: bool = True,
) -> dict[str, Any]:
    """Monte Carlo replays of bars k+1..last. Same draws and order as the original. `chart` False
    leaves out the fan chart's bands, a second run of 2,000 paths that no number here needs."""
    n = len(pool)
    long = side == "buy"
    risk = (entry - stop) if long else (stop - entry)
    r_target = round(((target - entry) if long else (entry - target)) / risk, 4)

    def slot(rng: random.Random, i: int) -> int:
        return i if window == 0 else min(n - 1, max(1, i + rng.randint(-window, window)))

    rng = random.Random(seed)  # nosec B311 - a seeded simulation, repeatable on purpose
    choice = rng.choice
    outcomes: list[str] = []
    closes: list[float] = []
    paths: list[list[float]] = []
    for r in range(replays):
        p = entry
        outcome: str | None = None
        keep = r < SAMPLE_PATHS
        path = [entry]
        for i in range(k + 1, last + 1):
            _o, h, lo, c = choice(pool[slot(rng, i)])
            hi, low, cl = p * h, p * lo, p * c
            if outcome is None:
                if long:
                    if low <= stop:
                        outcome = "stop"  # both inside one bar: count the loss (conservative)
                    elif hi >= target:
                        outcome = "target"
                elif hi >= stop:
                    outcome = "stop"
                elif low <= target:
                    outcome = "target"
            p = cl
            if keep:
                path.append(round(p, 2))
        outcomes.append(outcome or "close")
        closes.append(p)
        if keep:
            paths.append(path)
    cnt = {x: outcomes.count(x) for x in ("target", "stop", "close")}
    green = sum(
        1
        for o, p in zip(outcomes, closes, strict=True)
        if o == "target" or (o == "close" and (p > entry if long else p < entry))
    )
    rs = [
        r_target
        if o == "target"
        else -1.0
        if o == "stop"
        else ((p - entry) if long else (entry - p)) / risk
        for o, p in zip(outcomes, closes, strict=True)
    ]
    srt = sorted(closes)
    # percentile bands per bar for the fan chart: a second run of 2,000 paths, same seed
    rng = random.Random(seed)  # nosec B311 - as above
    choice = rng.choice
    allp: list[list[float]] = []
    for _ in range(BAND_PATHS if chart else 0):
        p = entry
        path = [entry]
        for i in range(k + 1, last + 1):
            _o, _h, _lo, c = choice(pool[slot(rng, i)])
            p = p * c
            path.append(p)
        allp.append(path)
    bands = []
    for j in range(last - k + 1 if chart else 0):
        col = sorted(pp[j] for pp in allp)
        bands.append([round(pct(col, q), 2) for q in BAND_Q])
    lo_, hi_ = pct(srt, 0.01), pct(srt, 0.99)
    width = (hi_ - lo_) / HIST_BINS
    bins = [0] * HIST_BINS
    for c in srt:
        b = int((c - lo_) / width) if width > 0 else 0
        if 0 <= b < HIST_BINS:
            bins[b] += 1
    return {
        "replays": replays,
        "seed": seed,
        "window": window,
        "bars_left": last - k,
        "p_target": round(cnt["target"] / replays, 4),
        "p_stop": round(cnt["stop"] / replays, 4),
        "p_neither": round(cnt["close"] / replays, 4),
        "p_green": round(green / replays, 4),
        "median_close": round(pct(srt, 0.5), 2),
        "p5_close": round(pct(srt, 0.05), 2),
        "p95_close": round(pct(srt, 0.95), 2),
        "avg_R": round(statistics.mean(rs), 3),
        "r_at_target": r_target,
        "band_paths": len(allp),
        "bands": bands,
        "sample_paths": paths,
        "hist": {"lo": round(lo_, 2), "hi": round(hi_, 2), "bins": bins},
    }


# ---------------------------------------------------------------- the history replay


def opening_range(bars: Sequence[Bar] | Mapping[int, Bar], n: int) -> tuple[float, float]:
    """(high, low) of the first n bars of a session."""
    rows = [bars[i] for i in range(n)]
    return max(b.high for b in rows), min(b.low for b in rows)


def rule_stop(
    rule: Mapping[str, Any], oh: float, ol: float, entry: float, side: Side, tick: float
) -> float:
    long = side == "buy"
    r = rule["stop_rule"]
    if r == "or_mid":
        return away_from_entry((oh + ol) / 2, tick, side)
    if r in ("or_low", "or_high"):
        return away_from_entry(ol if long else oh, tick, side)
    frac = rule["stop_pct"] / 100.0
    return away_from_entry(entry * (1 - frac) if long else entry * (1 + frac), tick, side)


def history_replay(
    sessions: Sequence[Session],
    rule: Mapping[str, Any],
    last: int,
    market: Market,
    *,
    side: Side = "buy",
    tick: float = 0.05,
    cost_per_unit: float = 0.0,
) -> dict[str, Any]:
    """The plan's rule on every past full session: entry = the first bar after the opening
    range to close beyond it (up to the `until` bar), then stop first, then target, bar by
    bar, else the close at `until`."""
    long = side == "buy"
    n = rule["or_minutes"] // market.bar_minutes
    trades: list[dict[str, Any]] = []
    for d, bars in sessions:
        oh, ol = opening_range(bars, n)
        kk = next(
            (i for i in range(n, last + 1) if (bars[i].close > oh if long else bars[i].close < ol)),
            None,
        )
        if kk is None:
            continue
        e = to_tick(bars[kk].close, tick)
        s = rule_stop(rule, oh, ol, e, side, tick)
        risk = (e - s) if long else (s - e)
        if risk <= 0:
            continue
        t = to_tick(e + rule["target_r"] * risk if long else e - rule["target_r"] * risk, tick)
        oc = None
        for b in bars[kk + 1 : last + 1]:
            if (b.low <= s) if long else (b.high >= s):
                oc = "stop"
                break
            if (b.high >= t) if long else (b.low <= t):
                oc = "target"
                break
        cl = bars[last].close
        if oc == "target":
            r = ((t - e) if long else (e - t)) / risk
        elif oc == "stop":
            r = -1.0
        else:
            r = ((cl - e) if long else (e - cl)) / risk
        trades.append(
            {
                "date": d.isoformat(),
                "time": clock12(market.bar_end(d, kk).time()),
                "entry": e,
                "stop": s,
                "target": t,
                "outcome": oc or "close",
                "R": round(r, 2),
                "R_after_costs": round(r - cost_per_unit / risk, 2),
            }
        )
    avg = round(statistics.mean(x["R"] for x in trades), 3) if trades else None
    avg_net = round(statistics.mean(x["R_after_costs"] for x in trades), 3) if trades else None
    return {
        "sessions": len(sessions),
        "triggered": len(trades),
        "target": sum(1 for x in trades if x["outcome"] == "target"),
        "stop": sum(1 for x in trades if x["outcome"] == "stop"),
        "close": sum(1 for x in trades if x["outcome"] == "close"),
        "green": sum(1 for x in trades if x["R"] > 0),
        "avg_R": avg,
        "avg_R_after_costs": avg_net,
        "rule": dict(rule),
        "trades": trades,
    }


def resolve_rule(
    plan: TradePlan, entry_day: Mapping[int, Bar], market: Market, tick: float
) -> dict[str, Any] | None:
    """The rule the history replay uses: an opening-range breakout with the plan's range, its
    stop rule (or_mid, or_low / or_high, or 'pct' = the plan's stop distance as a percent of the
    entry) and its target R. 'auto' works the stop rule out from the plan day's own range. None
    when the setup is not an opening-range breakout."""
    if plan.setup.lower() != "orb":
        return None
    long = plan.long
    n = plan.or_minutes // market.bar_minutes
    rule: dict[str, Any] = {
        "setup": "orb",
        "or_minutes": plan.or_minutes,
        "stop_rule": plan.stop_rule,
        "target_r": plan.target_r,
        "stop_pct": round(100.0 * round(plan.risk, 2) / plan.entry, 4),
    }
    far = "or_low" if long else "or_high"
    half = tick / 2
    if rule["stop_rule"] == "auto":
        rule["stop_rule"] = "pct"
        if all(i in entry_day for i in range(n)):
            oh, ol = opening_range(entry_day, n)
            if abs(away_from_entry((oh + ol) / 2, tick, plan.side) - plan.stop) < half:
                rule["stop_rule"] = "or_mid"
            elif abs(away_from_entry(ol if long else oh, tick, plan.side) - plan.stop) < half:
                rule["stop_rule"] = far
    elif rule["stop_rule"] not in ("or_mid", far):
        rule["stop_rule"] = "pct"
    if rule["stop_rule"] != "pct":
        del rule["stop_pct"]
    return rule


# ---------------------------------------------------------------- the verdict


def lean(mc: Mapping[str, Any]) -> tuple[float, float, float] | None:
    """(gap, share, break_even): the target's share of the replays that hit one side, minus
    the share that breaks even at the target's R. None when nothing hit a side."""
    pt, ps = mc["p_target"], mc["p_stop"]
    if pt + ps <= 0:
        return None
    r = mc.get("r_at_target") or 1.0
    share, even = pt / (pt + ps), 1.0 / (1.0 + r)
    return share - even, share, even


def verdict(mc: Mapping[str, Any]) -> str:
    """One line from the numbers. Printed as is: never rewritten into an edge."""
    pt, ps = mc["p_target"], mc["p_stop"]
    until = mc["until_label"]
    lv = lean(mc)
    if lv is None:
        return (
            f"No replay reached the target or the stop by {until}: the price at {until} "
            "decides every one."
        )
    d, share, even = lv
    r = mc.get("r_at_target") or 1.0
    one_r = abs(r - 1.0) < 0.005
    if abs(d) < COIN_FLIP:
        head = "Close to a coin flip" if one_r else "Close to break-even"
    elif abs(d) < STRONG:
        head = "Leans toward the target" if d > 0 else "Leans toward the stop"
    else:
        head = "Strongly toward the target" if d > 0 else "Strongly toward the stop"
    odds = f"target first {100 * pt:.1f} % vs stop first {100 * ps:.1f} %"
    if one_r:
        return f"{head}: {odds}."
    return (
        f"{head}: at {round(r, 2):g}R the target has to come first in {100 * even:.0f} % of the "
        f"replays that hit one side; it did in {100 * share:.0f} % ({odds})."
    )


def verdict_notes(mc: Mapping[str, Any]) -> list[str]:
    """The lines printed right below the verdict, so nothing reads as one-sided."""
    notes = []
    until = mc["until_label"]
    lv = lean(mc)
    if mc.get("p_neither", 0) > MANY_NEITHER and lv is not None:
        notes.append(
            f"{100 * mc['p_neither']:.1f} % of the replays hit neither by {until}; the price at "
            f"{until} decides those."
        )
    avg = mc.get("avg_R")
    if lv and abs(lv[0]) >= COIN_FLIP and avg and (avg > 0) != (lv[0] > 0):
        notes.append(
            f"Average R is {avg:+.3f} all the same: the replays that hit neither pull it the "
            "other way."
        )
    cost_r = mc.get("cost_R")
    if cost_r:
        notes.append(
            f"After costs ({cost_r:.3f}R a trade), the average R is "
            f"{mc['avg_R_after_costs']:+.3f}."
        )
    return notes


# ---------------------------------------------------------------- the run


def cost_in_r(cost_per_unit: float, risk: float) -> float:
    return round(cost_per_unit / risk, 3) if cost_per_unit else 0.0


def with_costs(mc: Mapping[str, Any], cost_per_unit: float, risk: float) -> dict[str, Any]:
    """The same replays at another cost: what a trade costs moves its average after costs and
    nothing else, so a study simulates a plan once and reads it at each size's costs."""
    cost_r = cost_in_r(cost_per_unit, risk)
    return {**mc, "cost_R": cost_r, "avg_R_after_costs": round(mc["avg_R"] - cost_r, 3)}


def run(
    bars: Sequence[Bar],
    plan: TradePlan,
    *,
    market: Market = NSE,
    tick: float = 0.05,
    replays: int = DEFAULT_REPLAYS,
    seed: int = DEFAULT_SEED,
    window: int = 2,
    until: time | None = None,
    session_close: time | None = None,
    cost_per_unit: float = 0.0,
    chart: bool = True,
) -> dict[str, Any]:
    """Completed bars (the plan's day up to at least the entry bar, and the sessions before it)
    plus a plan -> the Time Machine's result. `session_close` is the plan day's close when it
    is not the market's usual one; `cost_per_unit` the round-trip trading cost of one unit at
    the entry, counted as R after costs."""
    plan.check(market)
    if not 1 <= replays <= 1_000_000:
        raise TimeMachineError("replays must be between 1 and 1,000,000")
    if not 0 <= window <= 10:
        raise TimeMachineError("the window must be between 0 and 10 bars")
    end = session_close or market.closes
    until_t = until or end
    if Market.minutes_between(until_t, end) < 0:
        raise TimeMachineError(f"until must be no later than {clock12(end)}")
    try:
        last = market.slot_ending_at(until_t)
    except ValueError as exc:
        raise TimeMachineError(f"until: {exc}") from exc
    k = plan.entry_slot
    if last <= k:
        raise TimeMachineError(f"until {clock12(until_t)} leaves nothing to replay after the entry")
    days = split_sessions(bars, market)
    entry_day = days.get(plan.day, {})
    if k not in entry_day:
        raise TimeMachineError(
            f"the entry is not in the data: no complete bar closing "
            f"{clock12(market.bar_end(plan.day, k).time())} on {plan.day} for {plan.symbol}"
        )
    warnings = []
    eb = entry_day[k]
    if not eb.low - tick <= plan.entry <= eb.high + tick:
        warnings.append(
            f"the plan's entry {plan.entry:.2f} is outside that bar's range "
            f"{eb.low:.2f} to {eb.high:.2f}"
        )
    sessions, short = full_sessions(days, plan.day, market, n=last + 1)
    if len(sessions) < MIN_SESSIONS:
        raise TimeMachineError(
            f"only {len(sessions)} full session(s) of {plan.symbol} before {plan.day} in the "
            f"data; the time machine needs at least {MIN_SESSIONS}"
        )
    pool = build_pool(sessions, last + 1)
    mc = simulate(
        pool,
        plan.entry,
        plan.stop,
        plan.target,
        k,
        last,
        replays=replays,
        seed=seed,
        window=window,
        side=plan.side,
        chart=chart,
    )
    cost_r = cost_in_r(cost_per_unit, plan.risk)
    mc.update(
        until=f"{until_t:%H:%M}",
        until_label=clock12(until_t),
        pool_sessions=len(sessions),
        pool_from=sessions[0][0].isoformat(),
        pool_to=sessions[-1][0].isoformat(),
        band_times=[f"{market.bar_end(plan.day, j).time():%H:%M}" for j in range(k, last + 1)],
        cost_R=cost_r,
        avg_R_after_costs=round(mc["avg_R"] - cost_r, 3),
    )
    rule = resolve_rule(plan, entry_day, market, tick)
    if rule:
        history = history_replay(
            sessions, rule, last, market, side=plan.side, tick=tick, cost_per_unit=cost_per_unit
        )
    else:
        history = {
            "sessions": len(sessions),
            "triggered": 0,
            "rule": None,
            "trades": [],
            "note": "skipped: the history replay knows the opening-range breakout (orb) only, "
            f"this plan's setup is {plan.setup!r}",
        }
    return {
        "plan": {
            "symbol": plan.symbol,
            "side": plan.side,
            "date": plan.day.isoformat(),
            "setup": plan.setup,
            "entry": plan.entry,
            "entry_time": clock12(market.bar_end(plan.day, k).time()),
            "entry_slot": k,
            "stop": plan.stop,
            "target": plan.target,
            "risk_per_unit": round(plan.risk, 2),
            "target_r": plan.target_r,
            "stop_rule": rule["stop_rule"] if rule else plan.stop_rule,
        },
        "market": market.name,
        "mc": mc,
        "history": history,
        "verdict": verdict(mc),
        "verdict_notes": verdict_notes(mc),
        "warnings": warnings,
        "short_sessions_left_out": short,
        "note": (
            f"A simulation built from {plan.symbol}'s own last {len(sessions)} full sessions. It "
            "is not a prediction: results, news and circuit limits can do things those sessions "
            f"never did. Same seed, same numbers (seed {seed})."
        ),
    }
