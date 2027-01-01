"""Off-day research (Phase 6): the playbooks played again on recorded days, with the operator's
settings and with one setting changed at a time, checked walk-forward, written up, and turned into
proposals a person approves or rejects.

A study:

1. finds each recorded day's setups once: the same loop as a live day and a replay (the same watch
   list, the same playbooks), with a stand-in trader that notes each setup instead of trading it;
2. plays those setups through the real trade pipeline (exit plan, instrument, odds, size, the risk
   budget, the exits) for the current settings and for each variant: one setting a step away, inside
   the ranges the operator set (src.orchestrator.research_ranges). Trades stay in memory: a study
   writes no trades and no decisions;
3. asks the optimization agent for a few more changes to try, inside the same ranges. It is shown
   only the older half of the days; its ideas are played by the same code (src.orchestrator.ideas);
4. checks walk-forward: the days are split in time order into four parts; for each of the last
   three, the variant with the best average R on the parts before it (with enough trades) is
   picked, and judged on that part alone, beside the current settings on the same days. An agent's
   idea can be picked only for the two parts the agent was not shown;
5. proposes a change only when one variant was picked in at least two of the three parts, beat the
   current settings on each part it was picked for, by at least 0.05R over them all (an agent's
   idea: 0.1R, since new ones are tried every evening and luck finds some), over at least 20
   trades. A change that puts more money into a trade must also have made money after costs there,
   without a much deeper losing run. Nothing is applied: a proposal waits for a person, and one
   for a risk limit goes the way every risk limit goes (src.api.routes.research).

Every R here is after costs (each trade's net over what it could lose at its stop). The odds use
fewer replays than a live day (1,000, seed 19). A study is a simulation on past days: what it finds
is evidence, not a promise.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import Collection, Container, Mapping, Sequence
from copy import copy
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.engine.daytrade.market import Bar
from src.models.fo_underlying import FoUnderlying
from src.models.playbook_backtest import PlaybookBacktest
from src.models.research import ResearchProposal, ResearchStudy
from src.orchestrator import ideas as ideas_mod
from src.orchestrator import research_ranges as ranges
from src.orchestrator.house_limit import largest_position_pct
from src.orchestrator.loop import Orchestrator, recorded_day_sessions, regular_session
from src.orchestrator.playbooks import LABELS, PLAYBOOKS, Signal, with_buffer
from src.orchestrator.states import state_at
from src.orchestrator.trading import Trader

logger = structlog.get_logger(__name__)

STUDY_REPLAYS = 1_000
FOLDS = 4
SHOWN_PARTS = 2  # the older parts, the only ones the optimization agent is shown
MIN_TRADES_TO_PICK = 8
MIN_OOS_TRADES = 20
MIN_EDGE_R = 0.05
MIN_IDEA_EDGE_R = 0.10
CUT_OFF = "the app stopped while it was running"
TRIES_A_DAY = 2  # a study cut off is run again that day, but not for ever: it may be what stops it
# Changes that put more money into a trade, so they must earn it (see `_worth_more_money`).
SIZE_KEYS = frozenset({"max_position_pct", "instrument", "index_instrument"})
SETTING_OF = {lever.key: lever.setting for lever in ranges.LEVERS}
WORDS = {lever.key: lever.words for lever in ranges.LEVERS}
INSTRUMENT_WORDS = {
    "cash": "shares", "futures": "futures", "options": "options", "fits": "whatever fits",
}  # fmt: skip
_lock = asyncio.Lock()


@dataclass(frozen=True)
class Variant:
    name: str
    key: str | None = None  # the one setting it changes; None for the current settings
    value: float | str | None = None
    # a backtest's chosen settings (src.orchestrator.backtest): several at once
    more: tuple[tuple[str, Any], ...] = ()

    @property
    def overrides(self) -> dict[str, Any]:
        out = dict(self.more)
        if self.key:
            out[self.key] = self.value == "on" if self.key == "allow_short" else self.value
        return out


def named(key: str, value: Any) -> Variant:
    """A variant, under the one name its setting and value always have."""
    if key == "skip_playbook":
        words = "every playbook" if value == "none" else f"without {LABELS[value]}"
    elif key == "allow_short":
        words = "short selling" if value == "on" else "no short selling"
    elif key == "instrument":
        words = f"setups traded as {INSTRUMENT_WORDS[value]}"
    elif key == "index_instrument":
        as_what = "left out" if value == "skip" else f"as {INSTRUMENT_WORDS[value]}"
        words = f"index setups {as_what}"
    else:
        words = {
            "target_r": "target {:g}R",
            "stop_buffer_atr": "stop buffer {:g} ATR",
            "min_edge": "minimum edge {:+g}",
            "min_expected_r": "least expected R {:+g}",
            "max_cost_r": "costs at most {:g}R",
            "min_stop_pct": "least stop {:g}%",
            "max_position_pct": "position cap {:g}%",
        }[key].format(value)
    return Variant(words, key, value)


def _steps(current: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """One step either side of where each setting is. The cost guards and the least stop, while
    they are off, are tried at two values each."""
    r, buffer, edge = (
        float(current["target_r"] or 0.0),
        float(current["stop_buffer_atr"] or 0.0),
        float(current["min_edge"] or 0.0),
    )
    least, most = current.get("min_expected_r"), current.get("max_cost_r")
    # A tight stop makes the costs a large share of R (Dec 2026: stops 0.37% away on average,
    # costs 0.55R a trade): the least stop distance, tried at 0.3% and 0.5%, or either side.
    near = current.get("min_stop_pct")
    numbers: list[tuple[str, tuple[float, ...]]] = [
        ("target_r", (r - 0.5, r + 0.5)),
        ("stop_buffer_atr", tuple(sorted({max(0.25, buffer * 2.5), max(0.5, buffer * 5)}))),
        ("min_edge", (edge - 5, edge + 5)),
        ("min_expected_r", (0.0, 0.1) if least is None else (least - 0.1, least + 0.1)),
        ("max_cost_r", (0.25, 0.4) if most is None else (most * 0.6, most * 1.5)),
        ("min_stop_pct", (0.3, 0.5) if near is None else (near - 0.1, near + 0.1)),
    ]
    out: list[tuple[str, Any]] = []
    for key, values in numbers:
        out += [(key, round(v, ranges.BY_KEY[key].decimals) + 0.0) for v in values]
    skipped = current.get("skip_playbook") or "none"
    out += [("skip_playbook", pb) for pb in PLAYBOOKS if pb != skipped]
    if skipped != "none":
        out.append(("skip_playbook", "none"))
    if (cap := current.get("max_position_pct")) is not None:
        out += [("max_position_pct", float(round(v))) for v in (cap - 5, cap + 5, cap + 10)]
    for key in ("allow_short", "instrument", "index_instrument"):
        if (now := current.get(key)) is not None:
            out += [(key, v) for v in ranges.BY_KEY[key].choices if v != now]
    return out


def variants(
    current: Mapping[str, Any], allowed: Mapping[str, ranges.Range] | None = None
) -> list[Variant]:
    """The current settings, and one setting changed at a time, inside the operator's ranges."""
    allowed = ranges.current() if allowed is None else allowed
    out = {"current": Variant("current")}
    for key, value in _steps(current):
        if value != current.get(key) and ranges.allows(allowed, key, value):
            v = named(key, value)
            out.setdefault(v.name, v)
    return list(out.values())


def value_words(key: str, value: Any) -> str:
    """A setting's value as the report says it."""
    if value is None:
        return "off"
    if key == "skip_playbook":
        return "none" if value == "none" else str(LABELS.get(value, value))
    if key == "allow_short":
        return "allowed" if value == "on" else "off"
    if key in ("instrument", "index_instrument"):
        return "left out" if value == "skip" else INSTRUMENT_WORDS[value]
    if key in ("min_stop_pct", "max_position_pct"):
        return f"{value:g}%"
    return f"{value:g}"


# ---------------------------------------------------------------- a day's setups, once


def for_one_day(store: Any) -> Any:
    """`store` for playing one day: a store keeps the whole day it read last, every stock's
    1-minute prices, and a study has a store for each day. Sixty of them ran a machine out of
    memory (26 Dec 2026), so a day is played from a copy, dropped with its prices at the day's
    end."""
    return copy(store)


class SetupCollector(Trader):
    """The loop's trader for finding setups: notes each one the loop offers, trades nothing."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        super().__init__(session_factory, mode="replay", run_id=None, persist=False)
        self.found: list[Signal] = []
        self.held: dict[str, list[Bar]] = {}

    async def load_history(
        self, source: Any, symbols: Sequence[str], held: Mapping[str, list[Bar]] | None = None
    ) -> None:
        """Nothing is read here; what the choice of stocks read is kept for the day's trades."""
        if held and all(s in held for s in symbols):
            self.held = {s: held[s] for s in symbols}

    async def resume(self) -> int:
        return 0

    async def consider(self, signal: Signal, today: Sequence[Any], st: Any) -> list[Any]:
        self.found.append(signal)
        return []

    async def manage(self, source: Any, now: datetime, st: Any) -> list[Any]:
        return []


@dataclass
class DaySetups:
    day: date
    watched: list[str]
    setups: list[Signal] = field(default_factory=list)
    # the watched stocks' past sessions, kept only while the day is being played (`run_study`)
    history: dict[str, list[Bar]] = field(default_factory=dict)


async def collect(
    session_factory: async_sessionmaker[AsyncSession], source: Any, day: date, watch_count: int
) -> DaySetups:
    collector = SetupCollector(session_factory)
    orch = Orchestrator(
        session_factory,
        source,
        mode="replay",
        sessions=recorded_day_sessions(day),
        watch_count=lambda: watch_count,
        playbooks=lambda: True,
        trader=collector,
        record=False,
    )
    now, end = datetime.combine(day, time(9, 14)), datetime.combine(day, time(15, 31))
    while now <= end:
        await orch.tick(now, enabled=True)
        await asyncio.sleep(0)  # the app's other work goes on during a study
        now += timedelta(minutes=1)
    watched = list(orch.status.get("watching") or [])
    return DaySetups(day, watched, collector.found, collector.held)


async def simulate(
    session_factory: async_sessionmaker[AsyncSession],
    source: Any,
    setups: DaySetups,
    variant: Variant,
    lots: Mapping[str, int],
    replays: int = STUDY_REPLAYS,
    odds_seen: dict[Any, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One variant over one day's setups: the closed trades, in memory. `odds_seen` is shared by
    a day's variants: most change nothing about a setup's plan, so its odds are the same."""
    trader = Trader(
        session_factory,
        mode="replay",
        run_id=None,
        overrides=variant.overrides,
        persist=False,
        replays=replays,
        odds_seen=odds_seen,
    )
    trader.start_day(setups.day, {"fno_ban": frozenset(), "results": frozenset()}, lots)
    if setups.history:
        trader.use_history(setups.history)
    else:
        await trader.load_history(source, setups.watched)
        assert trader.book is not None
        setups.history = dict(trader.book.history)
    buffer = variant.overrides.get("stop_buffer_atr")
    by_minute: dict[datetime, list[Signal]] = {}
    for s in setups.setups:
        by_minute.setdefault(s.at, []).append(with_buffer(s, buffer) if buffer is not None else s)
    sessions = regular_session(setups.day)
    now = datetime.combine(setups.day, time(9, 15))
    end = datetime.combine(setups.day, time(15, 30))
    while now <= end:
        st = state_at(now, sessions)
        await trader.manage(source, now, st)
        for signal in by_minute.get(now, []):
            await trader.consider(signal, source.minute_bars(setups.day, signal.symbol, now), st)
        await asyncio.sleep(0)
        now += timedelta(minutes=1)
    await trader.close_all(source, end, state_at(end, sessions))
    return [r for r in trader.records.values() if r["status"] == "closed"]


# ---------------------------------------------------------------- the numbers


def r_of(record: Mapping[str, Any]) -> float | None:
    risk = float(record.get("max_loss") or 0.0)
    return None if record.get("net_pnl") is None or risk <= 0 else float(record["net_pnl"]) / risk


def _avg_of(records: Sequence[Mapping[str, Any]], key: str) -> float | None:
    """The average of `key` over what each trade could lose at its stop (gross P&L or costs),
    in R."""
    rs = [
        float(rec[key]) / float(rec["max_loss"])
        for rec in records
        if rec.get(key) is not None and float(rec.get("max_loss") or 0.0) > 0
    ]
    return round(sum(rs) / len(rs), 3) if rs else None


def worst_run(rs: Sequence[float]) -> float:
    """The deepest fall of the running total from its best, in R: the worst losing stretch."""
    total = best = worst = 0.0
    for r in rs:
        total += r
        best = max(best, total)
        worst = max(worst, best - total)
    return round(worst, 2)


def score(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rs = [r for rec in records if (r := r_of(rec)) is not None]
    nets = [float(rec.get("net_pnl") or 0.0) for rec in records]
    return {
        "trades": len(records),
        "won": sum(1 for n in nets if n > 0),
        "net": round(sum(nets), 2),
        "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
        "gross_r": _avg_of(records, "gross_pnl"),
        "cost_r": _avg_of(records, "costs"),
        "worst_run_r": worst_run(rs),
        "by_playbook": dict(Counter(str(rec.get("playbook")) for rec in records)),
    }


def chunks(days: Sequence[date], parts: int) -> list[list[date]]:
    """The days in time order, in `parts` runs of (nearly) equal length."""
    ordered = sorted(days)
    size, extra = divmod(len(ordered), parts)
    out, at = [], 0
    for i in range(parts):
        n = size + (1 if i < extra else 0)
        out.append(ordered[at : at + n])
        at += n
    return [c for c in out if c]


def walk_forward(
    results: Mapping[str, Mapping[date, list[dict[str, Any]]]],
    days: Sequence[date],
    folds: int = FOLDS,
    min_trades: int = MIN_TRADES_TO_PICK,
    ideas: Container[str] = (),
) -> dict[str, Any]:
    """For each part after the first: the variant with the best average R on the parts before it,
    judged on that part beside the current settings. The agent's `ideas` came from the older parts,
    so they are picked only for the parts it was not shown."""
    parts = chunks(days, folds)
    steps = []
    picked_all: list[dict[str, Any]] = []
    current_all: list[dict[str, Any]] = []
    for k in range(1, len(parts)):
        train = [d for p in parts[:k] for d in p]
        test = parts[k]
        ranking = []
        for name, by_day in results.items():
            if name in ideas and k < SHOWN_PARTS:
                continue
            s = score([rec for d in train for rec in by_day.get(d, [])])
            if s["trades"] >= min_trades and s["avg_r"] is not None:
                ranking.append((s["avg_r"], name == "current", name, s))
        ranking.sort(key=lambda x: (x[0], x[1]), reverse=True)
        picked = ranking[0][2] if ranking else "current"
        test_picked = [rec for d in test for rec in results[picked].get(d, [])]
        test_current = [rec for d in test for rec in results["current"].get(d, [])]
        picked_all += test_picked
        current_all += test_current
        steps.append(
            {
                "part": k + 1,
                "train": [train[0].isoformat(), train[-1].isoformat()],
                "test": [test[0].isoformat(), test[-1].isoformat()],
                "picked": picked,
                "picked_in_sample": ranking[0][3] if ranking else None,
                "picked_out_of_sample": score(test_picked),
                "current_out_of_sample": score(test_current),
            }
        )
    return {
        "steps": steps,
        "picked_out_of_sample": score(picked_all),
        "current_out_of_sample": score(current_all),
        "picks": dict(Counter(s["picked"] for s in steps)),
    }


def _worth_more_money(mine: Sequence[Mapping[str, Any]]) -> bool:
    """On the days it never saw: made money after costs in every part, and its worst losing run
    was not much deeper than the current settings' (a quarter and half an R more at most)."""
    picked = [s["picked_out_of_sample"] for s in mine]
    now = [s["current_out_of_sample"] for s in mine]
    deepest = max(float(s.get("worst_run_r") or 0.0) for s in picked)
    allowed = max(float(s.get("worst_run_r") or 0.0) for s in now) * 1.25 + 0.5
    return all(s["avg_r"] > 0 for s in picked) and deepest <= allowed


def proposal(
    wf: Mapping[str, Any], by_name: Mapping[str, Variant], ideas: Container[str] = ()
) -> Variant | None:
    """The variant the walk-forward supports, if any."""
    picks = Counter(wf["picks"])
    for name, n in picks.most_common():
        if name == "current" or n < 2:
            continue
        mine = [s for s in wf["steps"] if s["picked"] == name]
        mine_trades = sum(s["picked_out_of_sample"]["trades"] for s in mine)
        rs_mine = [s["picked_out_of_sample"]["avg_r"] for s in mine]
        rs_current = [s["current_out_of_sample"]["avg_r"] for s in mine]
        if None in rs_mine or None in rs_current or mine_trades < MIN_OOS_TRADES:
            continue
        if any(m <= c for m, c in zip(rs_mine, rs_current, strict=True)):
            continue  # one good part can carry an average: it must be better in each
        if by_name[name].key in SIZE_KEYS and not _worth_more_money(mine):
            continue
        weights = [s["picked_out_of_sample"]["trades"] for s in mine]
        weights_c = [s["current_out_of_sample"]["trades"] or 1 for s in mine]
        mine_r = sum(r * w for r, w in zip(rs_mine, weights, strict=True)) / sum(weights)
        cur_r = sum(r * w for r, w in zip(rs_current, weights_c, strict=True)) / sum(weights_c)
        if mine_r >= cur_r + (MIN_IDEA_EDGE_R if name in ideas else MIN_EDGE_R):
            return by_name[name]
    return None


def report_words(study: Mapping[str, Any]) -> str:
    """The study in plain sentences."""
    lines = [
        f"{study['days']} recorded days, {study['first_day']} to {study['last_day']}: "
        f"{study['setups']} setups found, each played with the current settings and "
        f"{len(study['variants']) - 1} variants.",
    ]
    lines += ideas_mod.report_lines(study.get("ideas") or [], study.get("ideas_note"))
    for name, s in study["overall"].items():
        r = "—" if s["avg_r"] is None else f"{s['avg_r']:+.2f}R"
        lines.append(
            f"{name}: {s['trades']} trades, {s['won']} won, {r} on average, ₹{s['net']:,.0f}."
        )
    now = study["overall"].get("current") or {}
    if all(now.get(k) is not None for k in ("gross_r", "cost_r", "avg_r")):
        lines.append(
            f"Where R goes with the current settings: {now['gross_r']:+.2f}R a trade before "
            f"costs, {now['cost_r']:.2f}R of costs, {now['avg_r']:+.2f}R after them."
        )
    wf = study["walk_forward"]
    p, c = wf["picked_out_of_sample"], wf["current_out_of_sample"]
    pr = "—" if p["avg_r"] is None else f"{p['avg_r']:+.2f}R"
    cr = "—" if c["avg_r"] is None else f"{c['avg_r']:+.2f}R"
    picks = ", ".join(f"{name} ({n}×)" for name, n in wf["picks"].items()) or "nothing"
    lines.append(
        f"Walk-forward: picked {picks}. On the days each pick never saw: {pr} over "
        f"{p['trades']} trades, against {cr} over {c['trades']} for the current settings."
    )
    lines.append(study["verdict"])
    lines.append("A simulation on past days: evidence, not a promise.")
    return "\n".join(lines)


# ---------------------------------------------------------------- a study


async def _lots(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """The F&O lot sizes, by underlying."""
    async with session_factory() as db:
        rows = (await db.execute(select(FoUnderlying.symbol, FoUnderlying.lot_size))).all()
    return {s: lot for s, lot in rows if lot}


def study_days(today: date, days: int) -> list[tuple[date, Any]]:
    """The last `days` recorded days before `today`, each with the store that has it."""
    from src.orchestrator.replay import recorded_days, store_for

    found = [date.fromisoformat(d["day"]) for d in recorded_days()]
    chosen = sorted(d for d in found if d < today)[-days:]
    return [(d, store) for d in chosen if (store := store_for(d)) is not None]


def current_values() -> dict[str, Any]:
    """Where each setting a study may change is now, by its lever."""
    s = get_settings()
    out: dict[str, Any] = {}
    for lever in ranges.LEVERS:
        value = largest_position_pct() if lever.is_risk_limit else getattr(s, lever.setting)
        out[lever.key] = float(value) if isinstance(value, int | float) else value
    return out


Results = dict[str, dict[date, list[dict[str, Any]]]]


async def run_study(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    requested_by: str,
    days: int | None = None,
    watch_count: int = 10,
    today: date | None = None,
    study_id: uuid.UUID | None = None,
) -> ResearchStudy:
    """A whole study. One at a time. Never raises: a failure is kept on the study row."""
    async with _lock:
        today = today or datetime.now(UTC).date()
        days = days or get_settings().orchestrator_research_days
        current, allowed = current_values(), ranges.current()
        trying = variants(current, allowed)
        sid = study_id or uuid.uuid4()
        params: dict[str, Any] = {
            "days": days,
            "watch_count": watch_count,
            "current": current,
            "variants": [v.name for v in trying],
            "ranges": {k: asdict(r) for k, r in allowed.items()},
            "replays": STUDY_REPLAYS,
        }

        async def keep_params() -> None:
            async with session_factory() as db:
                row = await db.get(ResearchStudy, sid)
                if row is None:
                    row = ResearchStudy(
                        id=sid, requested_by=requested_by[:64], status="running", days=0, report=""
                    )
                    db.add(row)
                row.params = dict(params)
                await db.commit()

        await keep_params()
        from src.orchestrator import agent_work

        await agent_work.record(
            session_factory, "optimization-agent", "research", "started",
            f"Started a research study: the current settings and {len(trying) - 1} variants, "
            f"each played over the last {days} recorded days.",
            details={"study": str(sid)},
        )  # fmt: skip
        try:
            chosen = study_days(today, days)
            if len(chosen) < FOLDS:
                raise ValueError(f"only {len(chosen)} recorded days; a study needs {FOLDS} or more")
            days_list = [d for d, _ in chosen]
            lots = await _lots(session_factory)
            results: Results = {}
            setups: dict[date, DaySetups] = {}

            async def play(some: Sequence[Variant], said: str) -> None:
                for v in some:
                    results[v.name] = {}
                for n, (day, store) in enumerate(chosen, start=1):
                    source = for_one_day(store)
                    odds: dict[Any, dict[str, Any]] = {}  # a plan is one day's, so its odds are too
                    if day not in setups:
                        setups[day] = await collect(session_factory, source, day, watch_count)
                    for v in some:
                        results[v.name][day] = await simulate(
                            session_factory, source, setups[day], v, lots, odds_seen=odds
                        )
                    setups[day].history = {}  # 60 days of them would not fit in memory
                    params["progress"] = {"what": said, "played": n, "of": len(chosen)}
                    await keep_params()

            await play(trying, "steps")
            shown = [d for part in chunks(days_list, FOLDS)[:SHOWN_PARTS] for d in part]
            given, note = await ideas_mod.ask(
                session_factory, results, shown, {v.name: v for v in trying}, current, allowed
            )
            extra = [named(i["key"], i["value"]) for i in given if i["refused"] is None]
            if extra:
                await play(extra, "ideas")
            by_name = {v.name: v for v in [*trying, *extra]}
            idea_names = {v.name for v in extra}
            unseen = [d for d in days_list if d not in set(shown)]
            for idea in given:
                if idea["name"] in idea_names:
                    idea["unseen"] = score(_over(results, idea["name"], unseen))
                    idea["current_unseen"] = score(_over(results, "current", unseen))
            overall = {name: score(_over(results, name, days_list)) for name in results}
            wf = walk_forward(results, days_list, ideas=idea_names)
            winner = proposal(wf, by_name, idea_names)
            verdict = await _verdict(session_factory, winner, current, idea_names)
            summary = {
                "days": len(days_list),
                "first_day": days_list[0].isoformat(),
                "last_day": days_list[-1].isoformat(),
                "setups": sum(len(s.setups) for s in setups.values()),
                "variants": list(by_name),
                "ideas": given,
                "ideas_note": note,
                "ideas_shown": [shown[0].isoformat(), shown[-1].isoformat()],
                "overall": overall,
                "walk_forward": wf,
                "verdict": verdict,
            }
            words = report_words(summary)
            async with session_factory() as db:
                row = await db.get(ResearchStudy, sid)
                assert row is not None
                row.status, row.finished_at = "done", datetime.now(UTC)
                row.first_day, row.last_day, row.days = days_list[0], days_list[-1], len(days_list)
                row.results, row.report = summary, words
                if winner is not None and winner.key is not None:
                    key = SETTING_OF[winner.key]
                    await db.execute(
                        update(ResearchProposal)
                        .where(ResearchProposal.key == key, ResearchProposal.status == "pending")
                        .values(status="superseded")
                    )
                    db.add(
                        ResearchProposal(
                            study_id=sid,
                            key=key,
                            current=current[winner.key],
                            proposed=winner.value,
                            reason=verdict,
                            evidence={
                                "walk_forward": wf,
                                "overall": overall[winner.name],
                                "current": overall["current"],
                                "from_agent": winner.name in idea_names,
                            },
                        )
                    )
                await db.commit()
                await db.refresh(row)
            logger.info("orchestrator.research_done", study=str(sid), days=len(days_list))
            await agent_work.record(
                session_factory, "optimization-agent", "research",
                "proposed" if winner is not None else "done",
                f"Finished the research study over {len(days_list)} days. {verdict}",
                details={"study": str(sid)},
            )  # fmt: skip
            return row
        except Exception as exc:  # noqa: BLE001 - kept on the row; the next study runs as usual
            logger.exception("orchestrator.research_failed", study=str(sid))
            async with session_factory() as db:
                row = await db.get(ResearchStudy, sid)
                assert row is not None
                row.status, row.finished_at = "failed", datetime.now(UTC)
                row.error = str(exc)[:500]
                await db.commit()
                await db.refresh(row)
            await agent_work.record(
                session_factory, "optimization-agent", "research", "failed",
                f"The research study could not finish: {str(exc)[:300]}",
                details={"study": str(sid)},
            )  # fmt: skip
            return row


def _over(results: Results, name: str, days: Sequence[date]) -> list[dict[str, Any]]:
    return [rec for d in days for rec in results[name].get(d, [])]


async def _verdict(
    session_factory: async_sessionmaker[AsyncSession],
    winner: Variant | None,
    current: Mapping[str, Any],
    ideas: Collection[str],
) -> str:
    if winner is None or winner.key is None:
        return (
            "No change is proposed: a change must do best on the earlier days in at least two "
            "checks, then beat the current settings on the later days each time, by "
            f"{MIN_EDGE_R}R or more over at least {MIN_OOS_TRADES} trades. None did all of that."
        )
    was, now = (value_words(winner.key, v) for v in (current[winner.key], winner.value))
    words = f"Proposed: the {WORDS[winner.key]} from {was} to {now}, for a person to approve or "
    words += "reject."
    if ranges.BY_KEY[winner.key].is_risk_limit:
        words += " It is a risk limit, so it changes the way every risk limit does."
    if winner.name in ideas:
        async with session_factory() as db:
            lately = await ideas_mod.tried_lately(db) + len(ideas)
        words += (
            f" The optimization agent suggested it; {lately} of its ideas were tested in the last "
            "30 days, and the more are tried, the likelier one does well by luck."
        )
    return words


def busy() -> bool:
    return _lock.locked()


async def close_cut_off(session_factory: async_sessionmaker[AsyncSession]) -> int:
    """How many studies and backtests the app's last stop cut off, now closed as failed. For the
    start of the app, before its first job: nothing works on a row that still says "running" then,
    and one left so would say it for good and keep "Run a study now" switched off."""
    async with session_factory() as db:
        closed = [
            list(
                await db.scalars(
                    update(kind)
                    .where(kind.status == "running")
                    .values(status="failed", error=CUT_OFF)
                    .returning(kind.id)
                )
            )
            for kind in (ResearchStudy, PlaybookBacktest)
        ]
        await db.commit()
    studies, backtests = closed
    if studies or backtests:
        logger.warning("orchestrator.cut_off", studies=len(studies), backtests=len(backtests))
    if studies:
        from src.orchestrator import agent_work

        await agent_work.record(
            session_factory, "optimization-agent", "research", "failed",
            f"The research study could not finish: {CUT_OFF}.",
            details={"study": str(studies[0])},
        )  # fmt: skip
    return len(studies) + len(backtests)


async def due(session_factory: async_sessionmaker[AsyncSession], now: datetime) -> bool:
    """Whether the day's study is still to come and could start at `now` (IST): on a day without a
    session, or after 19:00 on one, once a day, while `orchestrator_research` is on. One that the
    app's stop cut off is run once more."""
    from src.data.nse_calendar import is_nse_trading_day
    from src.engine.paper_trading.market_hours import IST

    if get_settings().orchestrator_research != "on":
        return False
    if is_nse_trading_day(now.date()) and now.time() < time(19, 0):
        return False
    async with session_factory() as db:
        since = datetime.combine(now.date(), time(0, 0), tzinfo=IST)
        errors = list(
            await db.scalars(select(ResearchStudy.error).where(ResearchStudy.started_at >= since))
        )
    return len(errors) < TRIES_A_DAY and all(error == CUT_OFF for error in errors)


async def run_research_job(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Off-day research on its own, when it is `due`."""
    from src.engine.paper_trading.market_hours import IST

    now = datetime.now(IST)
    if busy() or not await due(session_factory, now):
        return
    await run_study(session_factory, requested_by="research-schedule", today=now.date())
