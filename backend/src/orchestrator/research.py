"""Off-day research (Phase 6): the playbooks played again on recorded days, with the operator's
settings and with one setting changed at a time, checked walk-forward, written up, and turned into
proposals a person approves or rejects.

A study:

1. finds each recorded day's setups once: the same loop as a live day and a replay (the same watch
   list, the same playbooks), with a stand-in trader that notes each setup instead of trading it;
2. plays those setups through the real trade pipeline (exit plan, odds, size, the risk budget, the
   exits) for the current settings and for each variant: the target R half an R either side, a
   wider stop buffer, and the minimum edge five points either side. Trades stay in memory: a study
   writes no trades and no decisions;
3. checks walk-forward: the days are split in time order into four parts; for each of the last
   three, the variant with the best average R on the parts before it (with enough trades) is
   picked, and judged on that part alone, beside the current settings on the same days;
4. proposes a change only when one variant was picked in at least two of the three parts, did
   better than the current settings on the days it never saw, by at least 0.05R, over at least 20
   trades. Nothing is applied: a proposal waits for a person (src.api.routes.research).

Every R here is after costs (each trade's net over what it could lose at its stop). The odds use
fewer replays than a live day (1,000, seed 19). A study is a simulation on past days: what it finds
is evidence, not a promise.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.models.fo_underlying import FoUnderlying
from src.models.research import ResearchProposal, ResearchStudy
from src.orchestrator.loop import Orchestrator, recorded_day_sessions, regular_session
from src.orchestrator.playbooks import LABELS, PLAYBOOKS, Signal, with_buffer
from src.orchestrator.states import state_at
from src.orchestrator.trading import Trader

logger = structlog.get_logger(__name__)

DEFAULT_DAYS = 30
STUDY_REPLAYS = 1_000
FOLDS = 4
MIN_TRADES_TO_PICK = 8
MIN_OOS_TRADES = 20
MIN_EDGE_R = 0.05
SETTING_OF = {
    "target_r": "orchestrator_target_r",
    "stop_buffer_atr": "orchestrator_stop_buffer_atr",
    "min_edge": "orchestrator_min_edge",
    "min_expected_r": "orchestrator_min_expected_r",
    "max_cost_r": "orchestrator_max_cost_r",
    "min_stop_pct": "orchestrator_min_stop_pct",
    "skip_playbook": "orchestrator_skip_playbook",
}
WORDS = {
    "target_r": "target",
    "stop_buffer_atr": "stop buffer",
    "min_edge": "minimum edge",
    "min_expected_r": "least expected R after costs",
    "max_cost_r": "most costs, in R",
    "min_stop_pct": "least stop distance",
    "skip_playbook": "playbook left out",
    "max_position_pct": "position cap",
}
# Tried for the report, never proposed: the position cap is a two-person risk limit
# (src.orchestration.risk_limit_catalog), changed in Settings > Risk limits, not by one approval.
INFO_ONLY_POSITION_PCT = 25.0
_lock = asyncio.Lock()


@dataclass(frozen=True)
class Variant:
    name: str
    key: str | None = None  # the one setting it changes; None for the current settings
    value: float | str | None = None
    # a backtest's chosen settings (src.orchestrator.backtest): several at once
    more: tuple[tuple[str, Any], ...] = ()
    info_only: bool = False  # in the report, never picked by the walk-forward nor proposed

    @property
    def overrides(self) -> dict[str, Any]:
        out = dict(self.more)
        if self.key:
            out[self.key] = self.value
        return out


def variants(current: Mapping[str, Any]) -> list[Variant]:
    """The current settings, and one setting changed at a time. The two cost guards (off until a
    study proposes them) are tried at 0 and 0.1R expected after costs, and at costs of at most
    0.25R and 0.4R; once on, a step either side of where they are."""
    r, buffer, edge = (
        float(current["target_r"] or 0.0),
        float(current["stop_buffer_atr"] or 0.0),
        float(current["min_edge"] or 0.0),
    )
    out = [Variant("current")]
    for value in (r - 0.5, r + 0.5):
        if value >= 1.0:
            out.append(Variant(f"target {value:g}R", "target_r", round(value, 2)))
    for value in sorted({max(0.25, buffer * 2.5), max(0.5, buffer * 5)}):
        out.append(Variant(f"stop buffer {value:g} ATR", "stop_buffer_atr", round(value, 2)))
    for value in (edge - 5, edge + 5):
        out.append(Variant(f"minimum edge {value:+g}", "min_edge", round(value, 1)))
    least = current.get("min_expected_r")
    for value in (0.0, 0.1) if least is None else (least - 0.1, least + 0.1):
        out.append(Variant(f"least expected R {value:+.2g}", "min_expected_r", round(value, 2)))
    most = current.get("max_cost_r")
    for value in (0.25, 0.4) if most is None else (most * 0.6, most * 1.5):
        if value > 0:
            out.append(Variant(f"costs at most {value:.2g}R", "max_cost_r", round(value, 2)))
    # A tight stop makes the costs a large share of R (Dec 2026: stops 0.37% away on average,
    # costs 0.55R a trade): the least stop distance, tried at 0.3% and 0.5%, or either side.
    least_stop = current.get("min_stop_pct")
    for value in (0.3, 0.5) if least_stop is None else (least_stop - 0.1, least_stop + 0.1):
        if value > 0:
            out.append(Variant(f"least stop {value:.2g}%", "min_stop_pct", round(value, 2)))
    skipped = current.get("skip_playbook") or "none"
    for pb in PLAYBOOKS:
        if pb != skipped:
            out.append(Variant(f"without {LABELS[pb]}", "skip_playbook", pb))
    if skipped != "none":
        out.append(Variant("every playbook", "skip_playbook", "none"))
    out.append(
        Variant(
            f"position cap {INFO_ONLY_POSITION_PCT:g}%",
            "max_position_pct",
            INFO_ONLY_POSITION_PCT,
            info_only=True,
        )
    )
    return out


def value_words(key: str, value: Any) -> str:
    """A setting's value as the report says it."""
    if value is None:
        return "off"
    if key == "skip_playbook":
        return "none" if value == "none" else str(LABELS.get(value, value))
    if key == "min_stop_pct":
        return f"{value:g}%"
    return f"{value:g}"


# ---------------------------------------------------------------- a day's setups, once


class SetupCollector(Trader):
    """The loop's trader for finding setups: notes each one the loop offers, trades nothing."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        super().__init__(session_factory, mode="replay", run_id=None, persist=False)
        self.found: list[Signal] = []

    async def load_history(self, source: Any, symbols: Sequence[str]) -> None:
        return None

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
        now += timedelta(minutes=1)
    return DaySetups(day, list(orch.status.get("watching") or []), collector.found)


async def simulate(
    session_factory: async_sessionmaker[AsyncSession],
    source: Any,
    setups: DaySetups,
    variant: Variant,
    lots: Mapping[str, int],
    replays: int = STUDY_REPLAYS,
) -> list[dict[str, Any]]:
    """One variant over one day's setups: the closed trades, in memory."""
    trader = Trader(
        session_factory,
        mode="replay",
        run_id=None,
        overrides=variant.overrides,
        persist=False,
        replays=replays,
    )
    trader.start_day(setups.day, {"fno_ban": frozenset(), "results": frozenset()}, lots)
    await trader.load_history(source, setups.watched)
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
) -> dict[str, Any]:
    """For each part after the first: the variant with the best average R on the parts before it,
    judged on that part beside the current settings."""
    parts = chunks(days, folds)
    steps = []
    picked_all: list[dict[str, Any]] = []
    current_all: list[dict[str, Any]] = []
    for k in range(1, len(parts)):
        train = [d for p in parts[:k] for d in p]
        test = parts[k]
        ranking = []
        for name, by_day in results.items():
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


def proposal(wf: Mapping[str, Any], by_name: Mapping[str, Variant]) -> Variant | None:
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
        weights = [s["picked_out_of_sample"]["trades"] for s in mine]
        weights_c = [s["current_out_of_sample"]["trades"] or 1 for s in mine]
        mine_r = sum(r * w for r, w in zip(rs_mine, weights, strict=True)) / sum(weights)
        cur_r = sum(r * w for r, w in zip(rs_current, weights_c, strict=True)) / sum(weights_c)
        if mine_r >= cur_r + MIN_EDGE_R:
            return by_name[name]
    return None


def info_only_words(overall: Mapping[str, Any], by_name: Mapping[str, Variant]) -> str:
    """A sentence for each report-only variant that did better than the current settings."""
    now = (overall.get("current") or {}).get("avg_r")
    out = ""
    for name, v in by_name.items():
        mine = (overall.get(name) or {}).get("avg_r")
        if not v.info_only or now is None or mine is None or mine < now + MIN_EDGE_R:
            continue
        out += (
            f" The {name} did {mine:+.2f}R a trade against {now:+.2f}R: the "
            f"{WORDS.get(v.key or '', v.key)} is a two-person risk limit, so it is not proposed "
            "here; it can be asked for in Settings > Risk limits."
        )
    return out


def report_words(study: Mapping[str, Any]) -> str:
    """The study in plain sentences."""
    lines = [
        f"{study['days']} recorded days, {study['first_day']} to {study['last_day']}: "
        f"{study['setups']} setups found, each played with the current settings and "
        f"{len(study['variants']) - 1} variants.",
    ]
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
    s = get_settings()
    least, most = s.orchestrator_min_expected_r, s.orchestrator_max_cost_r
    least_stop = s.orchestrator_min_stop_pct
    return {
        "min_stop_pct": None if least_stop is None else float(least_stop),
        "skip_playbook": s.orchestrator_skip_playbook,
        "target_r": float(s.orchestrator_target_r),
        "stop_buffer_atr": float(s.orchestrator_stop_buffer_atr),
        "min_edge": float(s.orchestrator_min_edge),
        "min_expected_r": None if least is None else float(least),
        "max_cost_r": None if most is None else float(most),
    }


async def run_study(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    requested_by: str,
    days: int = DEFAULT_DAYS,
    watch_count: int = 10,
    today: date | None = None,
    study_id: uuid.UUID | None = None,
) -> ResearchStudy:
    """A whole study. One at a time. Never raises: a failure is kept on the study row."""
    async with _lock:
        today = today or datetime.now(UTC).date()
        current = current_values()
        trying = variants(current)
        sid = study_id or uuid.uuid4()
        async with session_factory() as db:
            row = await db.get(ResearchStudy, sid)
            if row is None:
                row = ResearchStudy(
                    id=sid, requested_by=requested_by[:64], status="running", days=0, report=""
                )
                db.add(row)
            row.params = {
                "days": days,
                "watch_count": watch_count,
                "current": current,
                "variants": [v.name for v in trying],
                "replays": STUDY_REPLAYS,
            }
            await db.commit()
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
            lots = await _lots(session_factory)
            results: dict[str, dict[date, list[dict[str, Any]]]] = {v.name: {} for v in trying}
            setups_total = 0
            for day, store in chosen:
                found = await collect(session_factory, store, day, watch_count)
                setups_total += len(found.setups)
                for v in trying:
                    results[v.name][day] = await simulate(session_factory, store, found, v, lots)
            days_list = [d for d, _ in chosen]
            overall = {
                name: score([rec for recs in by_day.values() for rec in recs])
                for name, by_day in results.items()
            }
            by_name = {v.name: v for v in trying}
            wf = walk_forward(
                {n: r for n, r in results.items() if not by_name[n].info_only}, days_list
            )
            winner = proposal(wf, by_name)
            if winner is None:
                verdict = (
                    "No change is proposed: no variant beat the current settings, on days it "
                    f"never saw, by {MIN_EDGE_R}R over {MIN_OOS_TRADES} trades or more."
                )
            else:
                assert winner.key is not None
                was = current[winner.key]
                verdict = (
                    f"Proposed: the {WORDS[winner.key]} from {value_words(winner.key, was)} to "
                    f"{value_words(winner.key, winner.value)}, for a person to approve or reject."
                )
            verdict += info_only_words(overall, by_name)
            summary = {
                "days": len(days_list),
                "first_day": days_list[0].isoformat(),
                "last_day": days_list[-1].isoformat(),
                "setups": setups_total,
                "variants": [v.name for v in trying],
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


def busy() -> bool:
    return _lock.locked()


async def run_research_job(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Off-day research on its own: on a day without a session, or after 19:00 IST on one, once a
    day, while `orchestrator_research` is on."""
    from src.data.nse_calendar import is_nse_trading_day
    from src.engine.paper_trading.market_hours import IST

    if get_settings().orchestrator_research != "on" or busy():
        return
    now = datetime.now(IST)
    if is_nse_trading_day(now.date()) and now.time() < time(19, 0):
        return
    async with session_factory() as db:
        since = datetime.combine(now.date(), time(0, 0), tzinfo=IST)
        done_today = (
            await db.execute(select(ResearchStudy.id).where(ResearchStudy.started_at >= since))
        ).first()
    if done_today:
        return
    await run_study(session_factory, requested_by="research-schedule", today=now.date())
