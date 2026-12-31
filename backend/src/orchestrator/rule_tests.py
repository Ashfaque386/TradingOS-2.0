"""Tests new trading rules on five years of one-minute prices (src.engine.rules), in the evening.

The desk's evening study changes one setting at a time of the rules it has, over the last weeks.
This asks the larger question: is there a rule worth trading at all? It tests a fixed list first,
then a few a night the optimization agent picks from the same rules inside fixed ranges
(src.orchestrator.rule_ideas). Plain code decides what passes (src.engine.rules.judge).

Every test is kept, the failures too, and runs once: its hidden year is looked at once. A pass
changes nothing: it is shown on Strategy > Research and in one alert, and adding a rule to paper
trading is a person's decision and separate work.

It runs under the study's lock, never in a trading day's desk hours, once the prices are there
(src.orchestration.minute_history_job).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.data import minute_history
from src.engine.paper_trading.market_hours import IST
from src.engine.rules import catalog
from src.engine.rules.money import Money
from src.engine.rules.play import Played, Stopped, play
from src.models.rule_test import RuleTest
from src.notifications.types import AlertLevel
from src.orchestration import minute_history_job
from src.orchestrator import research, rule_ideas
from src.orchestrator.trading import Limits

logger = structlog.get_logger(__name__)

VERSION = 1  # of the test code: a new one tests everything again
AGENT = rule_ideas.AGENT
ENOUGH = 0.9  # of the names, with prices up to about now
_progress: dict[str, int] = {}
_note: dict[str, str | None] = {"why": None}
_asked_on: date | None = None  # the day the agent was last asked


def _day(day: int) -> str:
    return (minute_history.EPOCH + timedelta(days=day)).isoformat()


async def _add(db: AsyncSession, tests: Sequence[catalog.Test], source: str, why: str = "") -> int:
    """Keeps the tests that are not kept yet, to be run. How many were new."""
    keys = [t.key for t in tests]
    known = set(
        (
            await db.execute(
                select(RuleTest.key).where(RuleTest.version == VERSION, RuleTest.key.in_(keys))
            )
        ).scalars()
    )
    new = [t for t in tests if t.key not in known]
    db.add_all(
        RuleTest(
            key=t.key, version=VERSION, rule=t.rule, universe=t.universe, params=dict(t.params),
            source=source, why=why, status="waiting", results={},
        )
        for t in new
    )  # fmt: skip
    return len(new)


async def _waiting(db: AsyncSession) -> list[RuleTest]:
    rows = await db.execute(
        select(RuleTest)
        .where(RuleTest.version == VERSION, RuleTest.status == "waiting")
        .order_by(RuleTest.created_at)
    )
    return list(rows.scalars())


async def every(db: AsyncSession) -> list[RuleTest]:
    """Every test of this version, the newest first."""
    rows = await db.execute(
        select(RuleTest)
        .where(RuleTest.version == VERSION)
        .order_by(RuleTest.tested_at.desc().nulls_first(), RuleTest.created_at.desc())
    )
    return list(rows.scalars())


def results_of(p: Played, money: Money) -> dict[str, Any]:
    kept = asdict(money)
    kept.pop("lots")
    return {
        "why": p.verdict.why, "shown": p.verdict.shown,
        "years": [{**y, "to": _day(y["to"])} for y in p.verdict.years],
        "hidden": p.verdict.hidden, "left_out": p.left_out, "names": p.names,
        "first_day": _day(p.first_day), "last_day": _day(p.last_day), "money": kept,
    }  # fmt: skip


async def _money(session_factory: async_sessionmaker[AsyncSession]) -> Money:
    lim = Limits.resolve()
    lots = await research._lots(session_factory)
    return Money(
        max_loss=lim.max_loss_per_trade, position=lim.money.position,
        option_cost=lim.money.dearest_option, option_gap_pct=lim.index_gap_pct,
        lots={s: lots[s] for s in minute_history.INDICES if s in lots},
    )  # fmt: skip


async def _run_waiting(
    session_factory: async_sessionmaker[AsyncSession],
    root: Path,
    names: Sequence[str],
    at: datetime,
) -> list[RuleTest]:
    """Plays every waiting test, and keeps its result. Raises `Stopped` when the time is over."""
    async with session_factory() as db:
        rows = await _waiting(db)
        tests = []
        for row in rows:
            try:
                tests.append(catalog.make(row.rule, row.universe, row.params))
            except ValueError as exc:  # a rule that is gone since it was kept
                row.status, row.error = "failed", str(exc)[:500]
                row.tested_at = datetime.now(UTC)
        await db.commit()
    if not tests:
        return []
    money = await _money(session_factory)
    started = datetime.now(IST)

    def stop() -> str | None:
        return minute_history_job.desk_hours(at + (datetime.now(IST) - started))

    def progress(done: int, of: int) -> None:
        _progress.update(done=done, of=of, tests=len(tests))

    stocks = [s for s in names if s not in (*minute_history.INDICES, minute_history.VIX)]
    played = await asyncio.to_thread(
        play, tests, stocks, lambda s: minute_history.read(root, s), minute_history.VIX, money,
        stop=stop, progress=progress,
    )  # fmt: skip
    by_key = {p.test.key: p for p in played}
    async with session_factory() as db:
        done = [r for r in await _waiting(db) if r.key in by_key]
        for row in done:
            p = by_key[row.key]
            row.status, row.passed = "done", p.verdict.passed
            row.results, row.tested_at = results_of(p, money), datetime.now(UTC)
        await db.commit()
        for row in done:
            await db.refresh(row)
    return done


async def _tell(session_factory: async_sessionmaker[AsyncSession], done: list[RuleTest]) -> None:
    from src.notifications.dispatch import notify
    from src.orchestrator import agent_work

    if not done:
        return
    passed = [catalog.make(r.rule, r.universe, r.params).words for r in done if r.passed]
    said = f"Tested {len(done)} trading rule{'s' if len(done) != 1 else ''} on years of prices: "
    said += f"{len(passed)} passed." if passed else "none passed."
    await agent_work.record(
        session_factory, AGENT, "research", "done", said, details={"passed": passed}
    )
    if passed:
        await notify(
            AlertLevel.REPORT,
            title="A trading rule passed its tests",
            body="; ".join(passed) + ". Nothing changes by itself: see Strategy > Research.",
        )


async def run(
    session_factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> list[RuleTest]:
    """The night's tests; what was tested. Never raises."""
    global _asked_on
    at = now or datetime.now(IST)
    done: list[RuleTest] = []
    try:
        why = await minute_history_job.why_not_now(session_factory, at)
        if why is not None:
            _note["why"] = why
            return []
        names = await minute_history_job.symbols(session_factory)
        root = Path(get_settings().data_lake_path)
        last = minute_history.last_finished_session(at)
        years = get_settings().minute_history_years
        ready = await asyncio.to_thread(minute_history.ready, root, names, last, years)
        needed = {*minute_history.INDICES, minute_history.VIX}
        if not names or len(ready) < ENOUGH * len(names) or not needed <= set(ready):
            _note["why"] = "the prices are still being fetched"
            return []
        async with research._lock:
            async with session_factory() as db:
                await _add(db, catalog.STANDARD, "standard")
                await db.commit()
            done = await _run_waiting(session_factory, root, ready, at)
            if _asked_on != at.date():
                _asked_on = at.date()
                async with session_factory() as db:
                    tried = await every(db)
                ideas = await rule_ideas.ask(tried)
                async with session_factory() as db:
                    new = sum([await _add(db, [test], "agent", said) for test, said in ideas])
                    await db.commit()
                if new:
                    done += await _run_waiting(session_factory, root, ready, at)
            _note["why"] = None
    except Stopped as exc:
        _note["why"] = str(exc)
    except Exception:  # noqa: BLE001 - what waits is tried again at the next look
        logger.exception("rule_tests.failed")
        _note["why"] = "it failed; the next look tries again"
    finally:
        _progress.clear()
    try:
        await _tell(session_factory, done)
    except Exception:  # noqa: BLE001 - the results are kept; only the words about them are missing
        logger.exception("rule_tests.not_told")
    return done


async def run_rule_tests_job(session_factory: async_sessionmaker[AsyncSession]) -> None:
    await run(session_factory)


def status() -> dict[str, Any]:
    """What it is doing now, and why it is not when it is not."""
    return {"testing": dict(_progress) or None, "note": _note["why"]}
