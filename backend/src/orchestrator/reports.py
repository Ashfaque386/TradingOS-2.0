"""The playbooks' daily and weekly reports (Phase 5).

From the period's paper trades (`orchestrator_trades`) and decisions (`orchestrator_decisions`):
the P&L after costs, the trades won, the average R (each trade's net over what it could lose at
its stop), the best and the worst, each playbook and instrument, and what was weighed and why it
was not traded (no odds, odds under the minimum, not sized, blocked by the risk budget or the risk
gate), and what those setups would have made had they been traded (refused.py). Kept in
`orchestrator_reports`, sent at the `report` level, shown on the Trades screen.

Each closed trade is also checked for the day's mistakes, by rule, never by a model: stopped
within 15 minutes, costs over half of what it risked, taken on odds whose average R after costs was
below zero, or held to the session's end. The daily report counts and names them, the Evaluator's
review is given them, and the weekly report names the research variant that tests each pattern:
the loop is a mistake, a study, a proposal and a person's yes. Nothing here changes a setting.

The daily report at 15:45 on a trading day, the weekly on Saturday at 09:00 for the week before.
A report of a day with no trades says so: nothing happened is a result too. Replays are never in
a report.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.models.orchestrator_decision import OrchestratorDecision
from src.models.orchestrator_report import OrchestratorReport
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestrator import refused
from src.orchestrator.playbooks import LABELS

logger = structlog.get_logger(__name__)

DAILY_HOUR, DAILY_MINUTE = 15, 45
WEEKLY_DAY, WEEKLY_HOUR = "sat", 9
SKIP_WORDS = {
    ("odds", "skipped"): "skipped on their odds",
    ("size", "skipped"): "too big or too small to size",
    ("risk", "blocked"): "blocked by the risk budget or the risk gate",
    ("exit_plan", "skipped"): "with no workable stop",
    ("instrument", "skipped"): "with no instrument to trade them",
    ("signal", "stale"): "seen too late to trade",
    ("signal", "skipped"): "from the playbook left out",
}


FAST_STOP_MINUTES = 15
COST_HEAVY_R = 0.5
# what each mistake is, and what the off-day research tries against it
MISTAKES: dict[str, tuple[str, str]] = {
    "fast_stop": (
        f"stopped within {FAST_STOP_MINUTES} minutes",
        "the most-costs guard, which skips stops this close, the stop buffer and the least stop "
        "distance",
    ),
    "cost_heavy": (
        f"costs over {COST_HEAVY_R:g}R of what it risked",
        "the most-costs guard (Most costs, in R) and the least stop distance",
    ),
    "negative_odds": (
        "taken on odds with a negative average R after costs",
        "the least-expected-R guard (Least expected R after costs)",
    ),
    "held_to_close": (
        "held to the session's end",
        "the exits: neither its stop nor its target nor the flat-by time closed it",
    ),
}


def mistakes(trade: OrchestratorTrade) -> list[str]:
    """The rules a closed trade broke, in `MISTAKES`' order."""
    if trade.status != "closed":
        return []
    out = []
    if (
        trade.exit_reason == "stop"
        and trade.exit_at is not None
        and trade.exit_at - trade.entry_at <= timedelta(minutes=FAST_STOP_MINUTES)
    ):
        out.append("fast_stop")
    risk = float((trade.details or {}).get("max_loss") or 0.0) - float(trade.costs or 0.0)
    if risk > 0 and float(trade.costs or 0.0) > COST_HEAVY_R * risk:
        out.append("cost_heavy")
    expected = (trade.odds or {}).get("avg_R_after_costs")
    if isinstance(expected, int | float) and expected < 0:
        out.append("negative_odds")
    if trade.exit_reason == "session_end":
        out.append("held_to_close")
    return out


def _rs(x: float) -> str:
    return f"{'+' if x > 0 else '-' if x < 0 else ''}₹{abs(x):,.0f}"


def r_multiple(trade: OrchestratorTrade) -> float | None:
    """The trade's net P&L over what it could lose at its stop (costs included)."""
    risk = float((trade.details or {}).get("max_loss") or 0.0)
    if trade.net_pnl is None or risk <= 0:
        return None
    return trade.net_pnl / risk


def summarise(
    trades: list[OrchestratorTrade], decisions: list[OrchestratorDecision]
) -> dict[str, Any]:
    """The numbers of a period."""
    closed = [t for t in trades if t.status == "closed"]
    nets = [t.net_pnl or 0.0 for t in closed]
    rs = [r for t in closed if (r := r_multiple(t)) is not None]
    by_playbook: dict[str, dict[str, float]] = defaultdict(
        lambda: {"trades": 0, "won": 0, "net": 0.0}
    )
    by_instrument: dict[str, dict[str, float]] = defaultdict(
        lambda: {"trades": 0, "won": 0, "net": 0.0}
    )
    for t in closed:
        for bucket in (by_playbook[t.playbook], by_instrument[t.instrument]):
            bucket["trades"] += 1
            bucket["won"] += int((t.net_pnl or 0) > 0)
            bucket["net"] = round(bucket["net"] + (t.net_pnl or 0.0), 2)
    # each setup (a stock's playbook on a day) once: weighed when its signal was seen (in time or
    # too late), and skipped for the last reason it was not traded, so the reasons never add up to
    # more setups than were weighed (a restart weighs a stock again: it counts once)
    setups = refused.by_setup(decisions)
    weighed = len(setups)
    skipped: Counter[tuple[str, str]] = Counter()
    for ds in setups.values():
        if any(d.step == "order" for d in ds):
            continue
        last = [(d.step, d.verdict) for d in ds if (d.step, d.verdict) in SKIP_WORDS]
        if last:
            skipped[last[-1]] += 1
    tagged = {t: mistakes(t) for t in closed}
    mistake_counts = Counter(tag for tags in tagged.values() for tag in tags)
    best = max(closed, key=lambda t: t.net_pnl or 0.0, default=None)
    worst = min(closed, key=lambda t: t.net_pnl or 0.0, default=None)
    return {
        "trades": len(closed),
        "open": len(trades) - len(closed),
        "won": sum(1 for n in nets if n > 0),
        "net": round(sum(nets), 2),
        "gross": round(sum(t.gross_pnl or 0.0 for t in closed), 2),
        "costs": round(sum(t.costs for t in closed), 2),
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
        "best": {"symbol": best.symbol, "net": round(best.net_pnl or 0.0, 2)} if best else None,
        "worst": {"symbol": worst.symbol, "net": round(worst.net_pnl or 0.0, 2)} if worst else None,
        "by_playbook": dict(by_playbook),
        "by_instrument": dict(by_instrument),
        "weighed": weighed,
        "skipped": {f"{s}/{v}": n for (s, v), n in skipped.items()},
        "days": sorted({t.day.isoformat() for t in closed}),
        "mistakes": {k: mistake_counts[k] for k in MISTAKES if mistake_counts[k]},
        "mistaken_trades": [
            {
                "symbol": t.symbol,
                "playbook": t.playbook,
                "day": t.day.isoformat(),
                "net": round(t.net_pnl or 0.0, 2),
                "tags": tags,
            }
            for t, tags in sorted(tagged.items(), key=lambda kv: kv[0].entry_at)
            if tags
        ],
    }


def _pair(key: str) -> tuple[str, str]:
    step, verdict = key.split("/", 1)
    return step, verdict


def words(
    kind: str, start: date, end: date, n: dict[str, Any], mode: str = "paper"
) -> tuple[str, str]:
    """(title, body) in plain sentences."""
    when = f"{start:%A %d %B %Y}" if kind == "daily" else f"{start:%d %b} to {end:%d %b %Y}"
    title = f"{'Daily' if kind == 'daily' else 'Weekly'} report, {when}"
    if mode != "paper":
        title += f" ({mode})"
    lines: list[str] = []
    if n["trades"] == 0 and n["open"] == 0:
        lines.append(f"No {mode} trade was taken.")
    else:
        won = f"{n['won']} of {n['trades']} won" if n["trades"] else "none closed"
        avg = f", an average of {n['avg_r']:+.2f}R" if n["avg_r"] is not None else ""
        lines.append(
            f"{n['trades']} {mode} trade{'s' if n['trades'] != 1 else ''} closed, {won}: "
            f"{_rs(n['net'])} after {_rs(n['costs']).lstrip('+')} of costs{avg}."
        )
        if n["open"]:
            lines.append(f"{n['open']} still open.")
        if n["best"] and n["trades"] > 1:
            lines.append(
                f"Best {n['best']['symbol']} {_rs(n['best']['net'])}; worst "
                f"{n['worst']['symbol']} {_rs(n['worst']['net'])}."
            )
        for playbook, b in sorted(n["by_playbook"].items()):
            lines.append(
                f"{LABELS.get(playbook, playbook).capitalize()}: {int(b['trades'])} trade"
                f"{'s' if b['trades'] != 1 else ''}, {int(b['won'])} won, {_rs(b['net'])}."
            )
    counts = n.get("mistakes") or {}
    if counts:
        listed = ", ".join(f"{c} {MISTAKES[k][0]}" for k, c in counts.items())
        lines.append(f"Mistakes, by rule: {listed}.")
        if kind == "daily":
            for m in n.get("mistaken_trades") or []:
                lines.append(
                    f"- {m['symbol']} ({LABELS.get(m['playbook'], m['playbook'])}, "
                    f"{_rs(m['net'])}): {'; '.join(MISTAKES[t][0] for t in m['tags'])}."
                )
        else:
            top = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
            lines.append(
                "What the research tries against them: "
                + "; ".join(f"{MISTAKES[k][0]}, {MISTAKES[k][1]}" for k, _ in top)
                + "."
            )
    if n["weighed"]:
        parts = [f"{count} {SKIP_WORDS[_pair(k)]}" for k, count in n["skipped"].items()]
        lines.append(
            f"{n['weighed']} setup{'s' if n['weighed'] != 1 else ''} weighed"
            + (f"; {', '.join(parts)}." if parts else ".")
        )
    if said := refused.words(n.get("refused")):
        lines.append(said)
    lines.append(
        "Paper trades. A simulation is not a prediction."
        if mode == "paper"
        else "Live trades, at the broker's fills."
    )
    return title, "\n".join(lines)


async def build(
    db: AsyncSession,
    kind: str,
    start: date,
    end: date,
    mode: str = "paper",
    *,
    review: bool = False,
) -> OrchestratorReport:
    """The period's report for one mode, written (again) in place. `review`: the Evaluator's
    review beneath it, when a model answers (src.orchestrator.agents)."""
    trades = list(
        (
            await db.execute(
                select(OrchestratorTrade).where(
                    OrchestratorTrade.mode == mode,
                    OrchestratorTrade.day >= start,
                    OrchestratorTrade.day <= end,
                )
            )
        ).scalars()
    )
    decisions = list(
        (
            await db.execute(
                select(OrchestratorDecision).where(
                    OrchestratorDecision.mode == mode,
                    OrchestratorDecision.day >= start,
                    OrchestratorDecision.day <= end,
                )
            )
        ).scalars()
    )
    numbers = summarise(trades, decisions)
    if (missed := await refused.outcomes(decisions, rows=kind == "daily")) is not None:
        numbers["refused"] = missed
    title, body = words(kind, start, end, numbers, mode)
    if review and (numbers["trades"] or numbers["open"] or numbers["weighed"]):
        from src.orchestrator import agents, lessons

        before: list[str] = []
        alike: list[str] = []
        if kind == "daily":
            before = await lessons.recent(db, start, mode)
            known = [start.isoformat(), *await lessons.recent_days(db, start, mode)]
            alike = await lessons.alike(lessons.words(start, numbers), known)
        said = await agents.sign(
            "evaluator", agents.review_task(body, numbers.get("mistakes"), before, alike)
        )
        if said:
            numbers["review"] = said.text
            numbers["review_by"] = said.signature()
            body = f"{body}\n\nReview (Evaluator, {said.signature()}): {said.text}"
    stmt = pg_insert(OrchestratorReport).values(
        kind=kind, mode=mode, period_start=start, period_end=end, title=title, body=body,
        numbers=numbers,
    )  # fmt: skip
    await db.execute(
        stmt.on_conflict_do_update(
            constraint="uq_orchestrator_reports_period",
            set_={"period_end": end, "title": title, "body": body, "numbers": numbers,
                  "created_at": datetime.now().astimezone()},
        )
    )  # fmt: skip
    await db.commit()
    row = (
        await db.execute(
            select(OrchestratorReport)
            .where(
                OrchestratorReport.kind == kind,
                OrchestratorReport.period_start == start,
                OrchestratorReport.mode == mode,
            )
            .execution_options(populate_existing=True)  # the row just written, not a cached copy
        )
    ).scalar_one()
    return row


async def credit_daily(
    session_factory: async_sessionmaker[AsyncSession], report: OrchestratorReport
) -> None:
    """The day's report, credited to the agents who did its parts (src.orchestrator.agent_work):
    the mistakes, the Evaluator's review, and the lesson kept. Never raises."""
    from src.orchestrator import agent_work, lessons

    n = report.numbers or {}
    m = n.get("mistakes") or {}
    if n.get("trades"):
        found = ", ".join(f"{c} {MISTAKES[k][0]}" for k, c in m.items() if k in MISTAKES)
        await agent_work.record(
            session_factory, "post-trade-review-agent", "review", "mistakes" if m else "clean",
            f"Checked the day's {n['trades']} closed trade(s) for mistakes, by rule: "
            f"{found or 'none broke one'}.",
            details={"mistakes": m},
        )  # fmt: skip
    if review := n.get("review"):
        await agent_work.record(
            session_factory, "evaluator", "review", "written",
            f"Wrote the day's review ({n.get('review_by') or 'writer not recorded'}): "
            f"{str(review)[:300]}",
        )  # fmt: skip
    kept, why_not = await lessons.keep(session_factory)
    earlier = f" (with {kept - 1} from earlier days)" if kept > 1 else ""
    where = (
        f" and in the memory{earlier}"
        if why_not is None
        else " (with the reports only: the memory is not available now, and gets it later)"
    )
    text = lessons.words(report.period_start, n)
    await agent_work.record(
        session_factory, "memory-agent", "memory", "kept",
        f"Kept the day's lesson for the next reviews and the CEO chat{where}: {text[:300]}",
        details={"in_memory": why_not is None, "stored": kept},
    )  # fmt: skip


async def modes_in(db: AsyncSession, start: date, end: date) -> list[str]:
    """The modes a period's report is written for: paper always, live when it traded or decided
    anything live."""
    live = (
        await db.execute(
            select(OrchestratorDecision.id)
            .where(
                OrchestratorDecision.mode == "live",
                OrchestratorDecision.day >= start,
                OrchestratorDecision.day <= end,
            )
            .limit(1)
        )
    ).first()
    return ["paper", "live"] if live else ["paper"]


async def run_daily_report_job(
    session_factory: async_sessionmaker[AsyncSession], today: date | None = None
) -> OrchestratorReport | None:
    """The day's report after the close, on a trading day. Never raises."""
    from src.data.nse_calendar import is_nse_trading_day
    from src.engine.paper_trading.market_hours import IST
    from src.notifications.dispatch import notify
    from src.notifications.types import AlertLevel

    day = today or datetime.now(IST).date()
    if not is_nse_trading_day(day):
        return None
    try:
        report = None
        async with session_factory() as db:
            for mode in await modes_in(db, day, day):
                report = await build(db, "daily", day, day, mode, review=True)
                await notify(AlertLevel.REPORT, title=report.title, body=report.body)
                if mode == "paper":
                    await credit_daily(session_factory, report)
        return report
    except Exception:  # noqa: BLE001 - tomorrow's runs as usual
        logger.exception("orchestrator.daily_report_failed")
        return None


async def run_weekly_report_job(
    session_factory: async_sessionmaker[AsyncSession], today: date | None = None
) -> OrchestratorReport | None:
    """The week before's report (Monday to Friday), on Saturday morning. Never raises."""
    from src.engine.paper_trading.market_hours import IST
    from src.notifications.dispatch import notify
    from src.notifications.types import AlertLevel

    day = today or datetime.now(IST).date()
    monday = day - timedelta(days=day.weekday())
    if day.weekday() < 5:  # run mid-week by hand: the week so far
        start, end = monday, day
    else:
        start, end = monday, monday + timedelta(days=4)
    try:
        report = None
        async with session_factory() as db:
            for mode in await modes_in(db, start, end):
                report = await build(db, "weekly", start, end, mode, review=True)
                await notify(AlertLevel.REPORT, title=report.title, body=report.body)
        return report
    except Exception:  # noqa: BLE001
        logger.exception("orchestrator.weekly_report_failed")
        return None
