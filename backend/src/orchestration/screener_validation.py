"""The Screener's validation harness (gap V1, docs/orderblock-analysis.md 2.12): replays kept
sessions through the same analysis the minute job runs, and writes what it measured to
docs/screener-validation.md, negative results included.

- **Replay**: for every stock and session, `analyze` (the function the live board calls) is given
  the session's bars up to each scored minute and the day's baselines; the forward returns and the
  event outcomes are read from the bars after it. The clock is injected as that cutoff: the score
  at minute t sees exactly what the live board had at t + 1 minute, nothing later.
- **Baselines**: a session the live job kept carries the baselines it used, and they are used as
  they were. A backfilled or downloaded session has none: they are rebuilt the way the live job
  builds them, from the sessions before it in the same store (volume curve, closing OI, the order
  blocks the replay itself carried over) and from daily candles (downloaded ones, or else
  aggregated from the kept minute bars, labelled "derived" in the report: the official close can
  differ slightly from the last minute's).
- **OI**: the score's OI input needs the futures OI at each minute. Sessions kept from
  this phase on record it with each bar; older and backfilled sessions do not, and there the OI
  input is left out exactly as the live score leaves it out, and the report says so.
- **Download**: fills a separate store (never the live one) with N past sessions from the
  connected broker, read-only, through its rate limiter, plus each stock's daily candles.

Analytics only: nothing here places an order or changes a limit, and nothing is scheduled; it runs
from scripts/validate_screener.py.
"""

import json
import multiprocessing
import random
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from src.engine.screener.analyze import Baselines, SymbolAnalysis, analyze
from src.engine.screener.bars import Bar, atr_series
from src.engine.screener.baselines import (
    DailyBar,
    completed,
    daily_atr,
    oi_baseline,
    reference,
    volume_curve,
)
from src.engine.screener.liquidity import LiquidityLevel
from src.engine.screener.order_blocks import OrderBlock
from src.engine.screener.params import CHOP_ER_THRESHOLD, WARM_UP_BARS
from src.engine.screener.score import COMPONENT_LABELS
from src.engine.screener.validation import (
    COMPONENTS,
    GATE_THRESHOLDS,
    HORIZONS,
    EventResult,
    EventSummary,
    GateRow,
    IcSummary,
    Observation,
    Rate,
    by_month,
    component,
    daily_ics,
    direction_hits,
    forward_return,
    gate_rows,
    level_counts,
    order_block_events,
    split_days,
    summarize_events,
    sweep_events,
    total_score,
    tune_gate,
)
from src.orchestration.screener_minute import (
    STORED_SESSIONS,
    Member,
    MinuteScreener,
    QuoteReader,
    ScreenerStore,
    _row_bar,
    _row_baselines,
)

logger = structlog.get_logger(__name__)

RECOMMENDED_SESSIONS = 60
DEFAULT_EVERY = 5  # score every 5th minute: forward windows of 15 and 30 minutes overlap anyway
DEFAULT_SEED = 20261206
DAILY_FOLDER = "daily"
DOWNLOAD_DAILY_DAYS = 45  # calendar days of daily candles before the first session (daily ATR)


# ---- reading a store ----


@dataclass(frozen=True, slots=True)
class SymbolHistory:
    """One stock across the sessions of a store, oldest first."""

    symbol: str
    days: tuple[date, ...]
    bars: tuple[tuple[Bar, ...], ...]  # per session; () where the stock has none
    kept: tuple[Baselines | None, ...]  # the baselines the live job used, when it kept the day
    closing_oi: tuple[float | None, ...]
    daily: tuple[DailyBar, ...] = ()  # downloaded daily candles, when the store has them


@dataclass(frozen=True, slots=True)
class SessionInfo:
    day: date
    kind: str  # "kept", "recovered" or "backfilled"
    symbols: int
    minute_oi: bool  # its bars carry the futures OI at each minute


def _session_kind(session: dict[str, Any]) -> str:
    if session.get("backfilled"):
        return "backfilled"
    if session.get("recovered"):
        return "recovered"
    return "kept"


def read_daily(store: ScreenerStore, symbol: str) -> tuple[DailyBar, ...]:
    path = store.root / DAILY_FOLDER / f"{symbol}.json"
    if not path.is_file():
        return ()
    rows = json.loads(path.read_text(encoding="utf-8"))
    return tuple(DailyBar(date.fromisoformat(r[0]), *(float(x) for x in r[1:6])) for r in rows)


def write_daily(store: ScreenerStore, symbol: str, daily: Sequence[DailyBar]) -> None:
    folder = store.root / DAILY_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    rows = [[b.day.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in daily]
    tmp = folder / f"{symbol}.tmp"
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    tmp.replace(folder / f"{symbol}.json")


def load_histories(
    store: ScreenerStore, *, since: date | None = None, until: date | None = None
) -> tuple[list[SessionInfo], list[SymbolHistory]]:
    """Every session of the store from `since` to `until` (inclusive), and each stock's history
    across them."""
    sessions = [
        s
        for s in store.sessions_before(date.max, limit=100_000)
        if (since is None or date.fromisoformat(s["day"]) >= since)
        and (until is None or date.fromisoformat(s["day"]) <= until)
    ]
    infos: list[SessionInfo] = []
    symbols: set[str] = set()
    for s in sessions:
        rows = s.get("bars", {})
        symbols.update(rows)
        minute_oi = any(r[6] for bars in rows.values() for r in bars[:1] if len(r) > 6)
        infos.append(
            SessionInfo(date.fromisoformat(s["day"]), _session_kind(s), len(rows), minute_oi)
        )
    days = tuple(i.day for i in infos)
    histories = []
    for symbol in sorted(symbols):
        bars = tuple(tuple(_row_bar(r) for r in s["bars"].get(symbol, [])) for s in sessions)
        kept = tuple(
            _row_baselines(s["baselines"][symbol]) if symbol in s.get("baselines", {}) else None
            for s in sessions
        )
        oi = tuple(
            float(s["closing_oi"][symbol]) if symbol in s.get("closing_oi", {}) else None
            for s in sessions
        )
        histories.append(SymbolHistory(symbol, days, bars, kept, oi, read_daily(store, symbol)))
    return infos, histories


# ---- baselines, as the live job builds them ----


def derived_daily(day: date, bars: Sequence[Bar]) -> DailyBar:
    """A day's candle from its minute bars (the official close can differ: NSE's is a weighted
    average of the last 30 minutes)."""
    return DailyBar(
        day,
        bars[0].open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        bars[-1].close,
        sum(b.volume for b in bars),
    )


def baselines_for(
    history: SymbolHistory, i: int, prior_blocks: Sequence[OrderBlock]
) -> tuple[Baselines, str]:
    """The baselines for session i, and where they came from: "kept" (as the live job used them),
    "daily candles", "derived" (daily candles aggregated from the minute bars) or "no daily ATR"
    (too little history: momentum, volatility and the forward returns cannot be computed)."""
    kept = history.kept[i]
    if kept is not None and kept.daily_atr is not None:
        return kept, "kept"
    day = history.days[i]
    earlier = list(range(max(0, i - STORED_SESSIONS), i))
    if history.daily:
        daily = list(history.daily)
        source = "daily candles"
    else:
        daily = [
            derived_daily(history.days[j], history.bars[j]) for j in range(i) if history.bars[j]
        ]
        source = "derived"
    atr = daily_atr(daily, day)
    prev = completed(daily, day)
    oi = oi_baseline(
        [(history.days[j], v) for j in earlier if (v := history.closing_oi[j]) is not None], day
    )
    baselines = Baselines(
        daily_atr=atr,
        prev_close=prev[-1].close if prev else None,
        reference=reference(daily, day),
        volume_curve=volume_curve([list(history.bars[j]) for j in earlier]),
        oi_prev_close=oi.prev_close,
        oi_median_abs_change=oi.median_abs_change,
        prior_blocks=tuple(prior_blocks),
    )
    return baselines, source if atr is not None else "no daily ATR"


# ---- the replay ----


def scored_minutes(n: int, every: int) -> list[int]:
    """The bars scored at: every `every`th from the first scoring minute (09:29's bar), and the
    last bar (whose analysis gives the day's order blocks)."""
    if n <= 0:
        return []
    minutes = list(range(min(WARM_UP_BARS - 1, n - 1), n, every))
    if minutes[-1] != n - 1:
        minutes.append(n - 1)
    return minutes


def minute_oi(bar: Bar) -> float | None:
    return bar.oi if bar.oi else None  # a cash candle's OI is 0 or missing: no futures OI known


def _level_key(level: LiquidityLevel) -> tuple[Any, ...]:
    return (level.kind, level.members) if level.members else (level.kind,)


@dataclass
class ReplayResult:
    observations: list[Observation] = field(default_factory=list)
    events: list[EventResult] = field(default_factory=list)
    levels: list[LiquidityLevel] = field(default_factory=list)
    sources: Counter[str] = field(default_factory=Counter)
    oi_minutes: int = 0  # scored minutes that had the futures OI

    def extend(self, other: "ReplayResult") -> None:
        self.observations.extend(other.observations)
        self.events.extend(other.events)
        self.levels.extend(other.levels)
        self.sources.update(other.sources)
        self.oi_minutes += other.oi_minutes


def observe(
    day: date, symbol: str, bars: Sequence[Bar], t: int, a: SymbolAnalysis, atr_d: float | None
) -> Observation:
    r = a.result
    return Observation(
        day=day,
        symbol=symbol,
        t=t,
        state=r.state,
        direction=r.direction,
        score=r.score,
        components=tuple(r.components.get(c) for c in COMPONENTS),
        efficiency_ratio=r.efficiency_ratio,
        forward=tuple(forward_return(bars, t, h, atr_d) for h in HORIZONS),
    )


def replay_symbol(
    history: SymbolHistory, every: int = DEFAULT_EVERY, seed: int = DEFAULT_SEED
) -> ReplayResult:
    """One stock through every session of its history. Sequential: each session's prior blocks
    are what the replay carried over from the session before it."""
    out = ReplayResult()
    prior: list[OrderBlock] = []
    for i, day in enumerate(history.days):
        bars = history.bars[i]
        if not bars:
            prior = []
            continue
        baselines, source = baselines_for(history, i, prior)
        out.sources[source] += 1
        # Seeded draws for the statistical baselines: nothing secret depends on them.
        rng = random.Random(f"{seed}:{day.isoformat()}:{history.symbol}")  # nosec B311
        settled: dict[tuple[Any, ...], LiquidityLevel] = {}
        final: SymbolAnalysis | None = None
        for t in scored_minutes(len(bars), every):
            oi = minute_oi(bars[t])
            final = analyze(bars[: t + 1], baselines, oi_now=oi)
            for level in final.liquidity:
                if level.status in ("swept", "broken"):
                    settled.setdefault(_level_key(level), level)
            if t + 1 >= WARM_UP_BARS:
                out.observations.append(
                    observe(day, history.symbol, bars, t, final, baselines.daily_atr)
                )
                out.oi_minutes += oi is not None
        if final is None:
            continue
        atr = atr_series(bars)
        out.events += order_block_events(day, history.symbol, bars, atr, final.blocks, rng)
        out.events += sweep_events(day, history.symbol, bars, atr, settled.values(), rng)
        levels = {_level_key(level): level for level in final.liquidity}
        levels.update(settled)
        out.levels += levels.values()
        prior = [b for b in final.blocks if b.mitigated_at is None]
    return out


def _replay_one(args: tuple[SymbolHistory, int, int]) -> ReplayResult:
    return replay_symbol(*args)


def replay(
    histories: Sequence[SymbolHistory],
    *,
    every: int = DEFAULT_EVERY,
    seed: int = DEFAULT_SEED,
    workers: int = 1,
) -> ReplayResult:
    """Every stock, in symbol order; with `workers` > 1 in that many processes (the result is the
    same: each stock's random baselines are seeded by the seed, the day and the stock)."""
    if every < 1:
        raise ValueError("every must be at least 1")
    out = ReplayResult()
    jobs = [(h, every, seed) for h in histories]
    if workers > 1 and len(jobs) > 1:
        # spawn, not fork: the caller may hold threads (a fork of a threaded process can deadlock)
        spawn = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=workers, mp_context=spawn) as pool:
            for part in pool.map(_replay_one, jobs):
                out.extend(part)
    else:
        for job in jobs:
            out.extend(_replay_one(job))
    return out


# ---- the report ----


@dataclass(frozen=True, slots=True)
class Findings:
    ic: dict[tuple[str, int], IcSummary]  # (measure, horizon) -> over all sessions
    ic_test: dict[tuple[str, int], IcSummary]  # the same over the last third only
    months: dict[int, dict[str, IcSummary]]  # horizon -> month -> total score
    direction: dict[int, Rate]
    gate_train: dict[int, list[GateRow]]
    gate_test: dict[int, list[GateRow]]
    tuned: dict[int, float | None]
    order_blocks: EventSummary
    sweeps: EventSummary
    level_counts: dict[str, dict[str, int]]
    train_days: int
    test_days: int


MEASURES = ("score", *COMPONENTS)


def analyse(result: ReplayResult) -> Findings:
    days = {o.day for o in result.observations}
    train, test = split_days(days)
    test_obs = [o for o in result.observations if o.day in test]
    train_obs = [o for o in result.observations if o.day in train]
    ic: dict[tuple[str, int], IcSummary] = {}
    ic_test: dict[tuple[str, int], IcSummary] = {}
    months: dict[int, dict[str, IcSummary]] = {}
    for h in HORIZONS:
        for name in MEASURES:
            measure = total_score if name == "score" else component(name)
            daily = daily_ics(result.observations, measure, h)
            ic[(name, h)] = IcSummary.of(daily.values())
            ic_test[(name, h)] = IcSummary.of(v for d, v in daily.items() if d in test)
            if name == "score":
                months[h] = by_month(daily)
    gate_train = {h: gate_rows(train_obs, h) for h in HORIZONS}
    return Findings(
        ic=ic,
        ic_test=ic_test,
        months=months,
        direction={h: direction_hits(result.observations, h) for h in HORIZONS},
        gate_train=gate_train,
        gate_test={h: gate_rows(test_obs, h) for h in HORIZONS},
        tuned={h: tune_gate(rows) for h, rows in gate_train.items()},
        order_blocks=summarize_events([e for e in result.events if e.kind == "order_block"]),
        sweeps=summarize_events([e for e in result.events if e.kind == "sweep"]),
        level_counts=level_counts(result.levels),
        train_days=len(train),
        test_days=len(test),
    )


def _f(x: float | None, digits: int = 3) -> str:
    return "–" if x is None else f"{x:.{digits}f}"


def _pct(x: float | None) -> str:
    return "–" if x is None else f"{100 * x:.1f}%"


def _rate(r: Rate) -> str:
    if r.value is None or r.interval is None:
        return "– (none resolved)"
    low, high = r.interval
    return f"{_pct(r.value)} ({_pct(low)}–{_pct(high)}, n = {r.total})"


def _label(name: str) -> str:
    if name == "score":
        return "Total score"
    label = COMPONENT_LABELS[name]
    return label[0].upper() + label[1:]  # "OI" stays "OI"


def render_report(
    sessions: Sequence[SessionInfo],
    result: ReplayResult,
    *,
    store: str,
    every: int,
    seed: int,
    generated_at: datetime,
) -> str:
    """docs/screener-validation.md. Says what it could not measure as plainly as what it did."""
    lines = [
        "# Screener validation",
        "",
        "Written by `backend/scripts/validate_screener.py` (gap V1; the plan is analysis section "
        "2.12, the method is `docs/screener/screener-method.md`). It replays kept sessions through "
        "the same `analyze` the live board runs, with the clock injected as each minute's cutoff, "
        "and measures what came after. **Analytics, not investment advice:** a positive result "
        "here says the score ranked moves in the past sessions, not that it will.",
        "",
    ]
    if not sessions:
        lines += [
            "## Not run yet",
            "",
            "There are no kept sessions to replay. Sessions come from live days (the Screener "
            "keeps each one after the close), from the first-day backfill (21 sessions), or from "
            "`python -m scripts.validate_screener download --sessions 60` with a broker connected. "
            f"Then run `python -m scripts.validate_screener replay`. {RECOMMENDED_SESSIONS} "
            "sessions are needed for a result; fewer give a first look.",
            "",
        ]
        return "\n".join(lines)

    findings = analyse(result)
    kinds = Counter(s.kind for s in sessions)
    oi_sessions = sum(1 for s in sessions if s.minute_oi)
    scored = sum(1 for o in result.observations if o.state == "scored")
    lines += [
        "## The run",
        "",
        "| | |",
        "|---|---|",
        f"| Generated | {generated_at:%Y-%m-%d %H:%M} UTC |",
        f"| Store | `{store}` |",
        f"| Sessions | {len(sessions)}: {sessions[0].day} to {sessions[-1].day} "
        f"({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))}) |",
        f"| Stocks | {len({o.symbol for o in result.observations})} |",
        f"| Scored minutes | every {every} min from 09:29: {len(result.observations):,} stock-"
        f'minutes, {scored:,} of them ranked (state "scored") |',
        f"| Baselines | {', '.join(f'{n} {k}' for k, n in sorted(result.sources.items()))} "
        "(stock-sessions) |",
        f"| Futures OI per minute | {oi_sessions} of {len(sessions)} sessions; "
        f"{result.oi_minutes:,} stock-minutes |",
        f"| Seed (baselines of the event studies) | {seed} |",
        "",
    ]
    if len(sessions) < RECOMMENDED_SESSIONS:
        lines += [
            f"**Only {len(sessions)} sessions** (the plan needs {RECOMMENDED_SESSIONS}). Read "
            "what follows as a first look: intervals are wide, and a month's figure may rest on "
            "a few days.",
            "",
        ]
    if not oi_sessions:
        lines += [
            "**The OI input is not measured:** none of these sessions recorded the futures OI at "
            "each minute (sessions kept from phase g4 on do), so the score ran without it, as the "
            "live score does when OI is missing.",
            "",
        ]

    lines += [
        "## 1. Rank IC",
        "",
        "Spearman correlation, across the stocks ranked at one minute, between each measure and "
        "the forward return in daily ATRs signed by the score's direction; a day's IC is the mean "
        f"of its minutes' (minutes with at least 10 ranked stocks), and t is over days. The last "
        f"third ({findings.test_days} sessions) is shown on its own; the weights were set before "
        "any of these sessions, so all of it is out of sample for them.",
        "",
        "| Measure | Horizon | Days | Mean IC | t | Days > 0 | Last third: mean IC (days) |",
        "|---|---|---|---|---|---|---|",
    ]
    for name in MEASURES:
        for h in HORIZONS:
            s, t_ = findings.ic[(name, h)], findings.ic_test[(name, h)]
            lines.append(
                f"| {_label(name)} | {h} min | {s.days} | {_f(s.mean)} | {_f(s.t_stat, 2)} | "
                f"{_pct(s.positive_share)} | {_f(t_.mean)} ({t_.days}) |"
            )
    lines += [
        "",
        "By month, total score:",
        "",
        "| Month | Horizon | Days | Mean IC |",
        "|---|---|---|---|",
    ]
    for h in HORIZONS:
        for month, s in findings.months[h].items():
            lines.append(f"| {month} | {h} min | {s.days} | {_f(s.mean)} |")
    lines += [
        "",
        "Direction alone: of the ranked stocks, the share that moved the way the score said "
        "(95% interval):",
        "",
    ]
    lines += [f"- {h} min: {_rate(findings.direction[h])}" for h in HORIZONS]

    lines += [
        "",
        "## 2. Chop gate",
        "",
        f"Stocks with a direction, kept (efficiency ratio at or above the threshold) against "
        f"dropped: mean signed forward return in daily ATRs, and the spread between them. Chosen "
        f"on the first {findings.train_days} sessions (largest spread, at least 5% of stocks on "
        f"each side), checked on the last {findings.test_days}. In use: {CHOP_ER_THRESHOLD}.",
        "",
    ]
    for h in HORIZONS:
        tuned = findings.tuned[h]
        current = next((r for r in findings.gate_test[h] if r.threshold == CHOP_ER_THRESHOLD), None)
        chosen = next((r for r in findings.gate_test[h] if r.threshold == tuned), None)
        lines += [
            f"**{h} minutes.** Chosen on the first part: {_f(tuned, 2)}. Spread on the last part: "
            f"{_f(current.spread if current else None)} at {CHOP_ER_THRESHOLD}, "
            f"{_f(chosen.spread if chosen else None)} at the chosen threshold.",
            "",
            "| Threshold | Kept | Dropped | Kept mean | Dropped mean | Spread | Kept size "
            "| Dropped size |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in findings.gate_train[h]:
            lines.append(
                f"| {r.threshold:.2f} | {r.kept:,} | {r.dropped:,} | {_f(r.kept_mean)} | "
                f"{_f(r.dropped_mean)} | {_f(r.spread)} | {_f(r.kept_abs)} | {_f(r.dropped_abs)} |"
            )
        lines.append("")
    lines.append(
        f"(Thresholds tried: {GATE_THRESHOLDS[0]} to {GATE_THRESHOLDS[-1]}; the tables are the "
        "first part. Size: the mean move either way, in daily ATRs.)"
    )

    ob, sw = findings.order_blocks, findings.sweeps
    lines += [
        "",
        "## 3. Event studies",
        "",
        "Each race starts after the bar and asks whether price goes half a 1-minute ATR the "
        "expected way before it goes past the stop; a bar that does both counts as a miss. The "
        "baselines run the same race from a random zone of the same width that the same bar "
        "trades into (same time), and with the same distances from random bars of the same "
        "session (random time). Rates are among races that finished, with 95% intervals.",
        "",
        "| | Events | Unresolved | Hit rate | Same time | Random time |",
        "|---|---|---|---|---|---|",
        f"| Order block, first test (stop half an ATR past the far edge) | {ob.events:,} | "
        f"{ob.unresolved:,} | {_rate(ob.rate)} | {_rate(ob.same_time)} | {_rate(ob.random_time)} |",
        f"| Liquidity sweep (stop past the sweep's extreme) | {sw.events:,} | {sw.unresolved:,} | "
        f"{_rate(sw.rate)} | – | {_rate(sw.random_time)} |",
        "",
        "Liquidity levels at the end of each session, by kind:",
        "",
        "| Kind | Swept | Broken | Pending | Untouched |",
        "|---|---|---|---|---|",
    ]
    for kind, counts in findings.level_counts.items():
        lines.append(
            f"| {kind} | {counts.get('swept', 0):,} | {counts.get('broken', 0):,} | "
            f"{counts.get('pending', 0):,} | {counts.get('untouched', 0):,} |"
        )
    lines += [
        "",
        "## 4. What this does not measure",
        "",
        "- Costs and slippage: these are price moves, not trades.",
        "- The 5-second sampling of a live session: kept sessions hold the official minute "
        "candles, so the replay sees cleaner highs and lows than the live board did (gap D1).",
        "- Overnight moves: every forward window ends inside its session.",
        "- Anything the weights should become: that is a separate, documented decision (V2).",
        "",
    ]
    return "\n".join(lines)


def summary_lines(result: ReplayResult) -> list[str]:
    """A few lines for the terminal."""
    findings = analyse(result)
    out = []
    for h in HORIZONS:
        s = findings.ic[("score", h)]
        out.append(
            f"total score, {h} min: mean IC {_f(s.mean)} over {s.days} days, t {_f(s.t_stat, 2)}"
        )
    out.append(
        f"order blocks: {_rate(findings.order_blocks.rate)}; sweeps: {_rate(findings.sweeps.rate)}"
    )
    return out


# ---- download ----


@dataclass(frozen=True, slots=True)
class DownloadSummary:
    sessions_written: int
    daily_files: int


async def download_sessions(
    reader: QuoteReader,
    members: Sequence[Member],
    store: ScreenerStore,
    day: date,
    sessions: int = RECOMMENDED_SESSIONS,
) -> DownloadSummary:
    """The last `sessions` trading days before `day` into `store`, the way the first-day backfill
    fetches them (official 1-minute cash candles; closing futures OI on the days after the last
    expiry), and each stock's daily candles for the baselines. Read-only, through the broker's rate
    limiter; never overwrites a session the store already has."""
    screener = MinuteScreener(store)
    screener.start_day(day, list(members))
    lookback = sessions * 2 + 10  # calendar days that hold that many sessions, holidays included
    written = await screener.backfill_history(reader, day, sessions, lookback)
    first = day - timedelta(days=lookback + DOWNLOAD_DAILY_DAYS)
    files = 0
    for member in members:
        try:
            candles = await reader.get_historical_candles(
                member.symbol, "day", first, day - timedelta(days=1)
            )
        except Exception as exc:  # a stock without daily history falls back to derived candles
            logger.warning("screener_validation.daily_failed", symbol=member.symbol, error=str(exc))
            continue
        daily = [
            DailyBar(c.timestamp.date(), c.open, c.high, c.low, c.close, float(c.volume))
            for c in candles
        ]
        if daily:
            write_daily(store, member.symbol, daily)
            files += 1
    logger.info("screener_validation.downloaded", sessions=written, daily_files=files)
    return DownloadSummary(written, files)


def write_report(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
