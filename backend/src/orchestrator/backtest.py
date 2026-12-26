"""Backtests of the playbooks (one pipeline, stage C): the recorded sessions from one day to
another, replayed through the orchestrator's own trade pipeline with the chosen playbooks and
settings.

Each day's setups are found as a live day finds them (src.orchestrator.research.collect: the loop
with a stand-in trader), the chosen playbooks' kept, and played through the real pipeline (exit
plan, the Time Machine's odds, the size, the day's risk budget, the fill with India's costs) with
the trades in memory (`Trader(persist=False)`). A backtest writes no trade and no decision: its
result is kept on its own row, with every trade, the running P&L after costs, and the numbers by
playbook. Futures and options on past days are modelled, as in a replay, and the result says so.

One heavy job at a time: a backtest and a research study share the research's lock.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.models.playbook_backtest import PlaybookBacktest
from src.orchestrator import research
from src.orchestrator.playbooks import LABELS

logger = structlog.get_logger(__name__)

MAX_DAYS = 60
# What a backtest may set: the Limits fields a replay's what-if takes (src.orchestrator.trading).
SETTABLE = (
    "target_r", "stop_buffer_atr", "min_edge", "instrument", "capital", "max_loss_per_trade",
    "max_daily_loss", "max_trades_per_day", "max_position_pct",
)  # fmt: skip
PLAYBOOKS = tuple(LABELS)


def days_between(first: date, last: date) -> list[tuple[date, Any]]:
    """The recorded days from `first` to `last`, each with the store that has it (at most 60)."""
    from src.orchestrator.replay import recorded_days, store_for

    found = sorted(
        d for x in recorded_days() if first <= (d := date.fromisoformat(x["day"])) <= last
    )
    return [(d, store) for d in found[-MAX_DAYS:] if (store := store_for(d)) is not None]


def curve(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The running P&L after costs, trade by trade, in day order."""
    total, out = 0.0, []
    for rec in records:
        total += float(rec.get("net_pnl") or 0.0)
        out.append(
            {"day": str(rec.get("day")), "symbol": rec.get("symbol"), "total": round(total, 2)}
        )
    return out


def trade_row(rec: Mapping[str, Any]) -> dict[str, Any]:
    r = research.r_of(rec)
    return {
        "day": str(rec.get("day")), "symbol": rec.get("symbol"), "playbook": rec.get("playbook"),
        "side": rec.get("side"), "instrument": rec.get("instrument"),
        "net": round(float(rec.get("net_pnl") or 0.0), 2),
        "r": round(r, 2) if r is not None else None, "exit": rec.get("exit_reason"),
    }  # fmt: skip


async def run_backtest(
    session_factory: async_sessionmaker[AsyncSession],
    backtest_id: uuid.UUID,
    *,
    watch_count: int = 10,
) -> PlaybookBacktest:
    """Runs a backtest the API wrote as `running`. Never raises: a failure is kept on its row."""
    async with research._lock:
        async with session_factory() as db:
            row = await db.get(PlaybookBacktest, backtest_id)
            assert row is not None
            params = dict(row.params)
        try:
            first = date.fromisoformat(params["first_day"])
            last = date.fromisoformat(params["last_day"])
            chosen = set(params.get("playbooks") or PLAYBOOKS)
            overrides = {k: v for k, v in (params.get("settings") or {}).items() if k in SETTABLE}
            days = days_between(first, last)
            if not days:
                raise ValueError(f"no recorded day between {first} and {last}")
            variant = research.Variant("backtest", more=tuple(sorted(overrides.items())))
            lots = await research._lots(session_factory)
            records: list[dict[str, Any]] = []
            for day, store in days:
                source = research.for_one_day(store)
                found = await research.collect(session_factory, source, day, watch_count)
                found.setups[:] = [s for s in found.setups if s.playbook in chosen]
                if found.setups:
                    records += await research.simulate(
                        session_factory, source, found, variant, lots
                    )
            records.sort(key=lambda r: str(r.get("day")))
            by_playbook = {
                p: research.score([r for r in records if r.get("playbook") == p])
                for p in sorted(chosen)
            }
            results = {
                "score": research.score(records),
                "by_playbook": by_playbook,
                "trades": [trade_row(r) for r in records],
                "curve": curve(records),
                "modelled": any(r.get("instrument") != "equity" for r in records),
            }
            async with session_factory() as db:
                row = await db.get(PlaybookBacktest, backtest_id)
                assert row is not None
                row.status, row.results = "done", results
                row.first_day, row.last_day, row.days = days[0][0], days[-1][0], len(days)
                row.finished_at = datetime.now(UTC)
                await db.commit()
                return row
        except Exception as exc:  # noqa: BLE001 - kept on the row, said on the page
            logger.exception("orchestrator.backtest_failed", backtest=str(backtest_id))
            async with session_factory() as db:
                row = await db.get(PlaybookBacktest, backtest_id)
                assert row is not None
                row.status, row.error = "failed", str(exc)[:500]
                row.finished_at = datetime.now(UTC)
                await db.commit()
                return row


async def latest(db: AsyncSession, limit: int = 20) -> Sequence[PlaybookBacktest]:
    return (
        (
            await db.execute(
                select(PlaybookBacktest).order_by(PlaybookBacktest.started_at.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )
