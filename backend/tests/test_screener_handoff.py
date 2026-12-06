"""Screener hand-off (phase (f)): the final board's top setups become strategy objectives for the
existing `run_strategy_pipeline`, once per stock a day, only when the operator turned it on, and
never anything more: no strategy goes past where the pipeline takes any strategy (Backtesting),
nothing is ordered, approved or promoted.
The boards and stocks here are test data; the strategy code comes from the pipeline's offline
fallback (no LLM key in tests), as in tests/test_orchestration_screener.py.
"""

import ast
import inspect
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from src.agents.llm_router import LlmProvider
from src.core.config import get_settings
from src.models.approval_request import ApprovalRequest
from src.models.audit_log import AuditLog
from src.models.daily_signal import DailySignal
from src.models.live_order_intent import LiveOrderIntent
from src.models.live_position import LivePosition
from src.models.live_trading_subscription import LiveTradingSubscription
from src.models.order import Order
from src.models.paper_fill import PaperFill
from src.models.paper_position import PaperPosition
from src.models.paper_trading_subscription import PaperTradingSubscription
from src.models.strategy import Strategy, StrategyStatus
from src.models.trade import Trade
from src.orchestration import screener_handoff
from src.orchestration.screener import candidate_name
from src.orchestration.screener_handoff import (
    FAILED_ACTION,
    HANDOFF_ACTION,
    HANDOFF_ACTOR,
    NO_LLM,
    handoff_name,
    objective_for,
    pick_setups,
    refusal,
    run_handoff,
)

IST = ZoneInfo("Asia/Kolkata")
# As far as run_strategy_pipeline takes any strategy; paper and live need promotion and approval.
PIPELINE_STATUSES = {
    StrategyStatus.IDEATION.value,
    StrategyStatus.CODING.value,
    StrategyStatus.BACKTESTING.value,
}
DAY = date(2026, 12, 4)


def _row(rank: int, symbol: str, **extra: Any) -> dict[str, Any]:
    return {
        "rank": rank,
        "previous_rank": None,
        "symbol": symbol,
        "sector": "Energy",
        "score": 90.0 - 7 * rank,
        "last_price": 1200.5,
        "components": {"liquidity": 80.0, "structure": 61.0},
        "missing": [],
        "efficiency_ratio": 0.4,
        "rvol": 1.8,
        **extra,
    }


def _final(bullish: list[dict], bearish: list[dict] = (), day: date = DAY, **extra: Any) -> dict:
    return {
        "as_of": datetime.combine(day, time(15, 31), tzinfo=IST).isoformat(),
        "day": day.isoformat(),
        "final": True,
        "partial_data": False,
        "bullish": bullish,
        "bearish": list(bearish),
        "off_board": {},
        **extra,
    }


BOARD = _final(
    [_row(1, "RELIANCE"), _row(2, "TCS"), _row(3, "INFY")],
    [_row(1, "SBIN"), _row(2, "ITC", missing=["oi"])],
)


@pytest.fixture
def handoff_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "screener_handoff", "on")
    monkeypatch.setattr(get_settings(), "screener_handoff_top_n", 2)
    # A provider counts as configured; the calls themselves still end in the pipeline's offline
    # fallback (no key in tests), which is what the tests below need.
    monkeypatch.setattr(
        screener_handoff, "configured_llm_providers", lambda: [LlmProvider.ANTHROPIC]
    )


async def _strategies(session_factory) -> list[Strategy]:
    async with session_factory() as db:
        return list(await db.scalars(select(Strategy).order_by(Strategy.name)))


# ---- which board, which setups, what objective ----


def test_only_the_days_full_final_board_is_handed_off():
    assert refusal(None) == "no board"
    assert refusal({**BOARD, "final": False}) == "not the day's final board"
    assert refusal({**BOARD, "partial_data": True}) == (
        "the final board was built from partial data"
    )
    assert refusal(BOARD) is None


def test_the_setups_are_each_boards_top_n_in_rank_order():
    shuffled = _final([_row(3, "C"), _row(1, "A"), _row(2, "B")], [_row(1, "X")])
    setups = pick_setups(shuffled, 2)
    assert [(s.side, s.rank, s.symbol) for s in setups] == [
        ("bullish", 1, "A"),
        ("bullish", 2, "B"),
        ("bearish", 1, "X"),
    ]


def test_the_objective_states_what_the_board_measured_and_promises_nothing():
    setup = pick_setups(BOARD, 1)[0]
    text = objective_for(setup, "2026-12-04")
    assert text.startswith("Generate a trading strategy for RELIANCE (Energy)")
    assert "final bullish board of 2026-12-04: rank 1, score 83 of 100" in text
    assert "last price 1,200.50" in text and "liquidity 80, structure 61" in text
    assert "analytics, not investment advice" in text
    assert "approved like any other before paper trading" in text


# ---- the run ----


async def test_off_by_default_nothing_is_handed_off(db_session_factory):
    assert get_settings().screener_handoff == "off"
    result = await run_handoff(BOARD, db_session_factory)
    assert result.reason == "the hand-off is off" and result.created == []
    assert await _strategies(db_session_factory) == []


async def test_a_board_that_is_not_final_or_full_hands_off_nothing(handoff_on, db_session_factory):
    for board in ({**BOARD, "final": False}, {**BOARD, "partial_data": True}, None):
        result = await run_handoff(board, db_session_factory)
        assert result.created == [] and result.reason
    assert await _strategies(db_session_factory) == []


async def test_the_top_setups_become_ideation_strategies_audited_by_the_handoff(
    handoff_on, db_session_factory
):
    result = await run_handoff(BOARD, db_session_factory)

    assert result.created == [
        handoff_name("RELIANCE", "2026-12-04"),
        handoff_name("TCS", "2026-12-04"),
        handoff_name("SBIN", "2026-12-04"),
    ]
    # ITC is second on the bearish board but its OI input is missing; INFY is third (top 2).
    assert result.skipped == [("ITC", "score input missing: oi")]

    strategies = await _strategies(db_session_factory)
    assert {s.name for s in strategies} == set(result.created)
    assert {s.status for s in strategies} <= PIPELINE_STATUSES
    assert all(s.created_by == HANDOFF_ACTOR for s in strategies)
    sbin = next(s for s in strategies if "SBIN" in s.name)
    assert "final bearish board of 2026-12-04: rank 1" in sbin.objective

    async with db_session_factory() as db:
        audits = list(await db.scalars(select(AuditLog).where(AuditLog.action == HANDOFF_ACTION)))
    assert len(audits) == 3
    assert {a.actor for a in audits} == {HANDOFF_ACTOR}
    by_symbol = {a.details["symbol"]: a for a in audits}
    assert by_symbol["SBIN"].details["board"] == "bearish"
    assert by_symbol["SBIN"].entity_id == str(sbin.id)
    assert by_symbol["RELIANCE"].details["board_as_of"] == BOARD["as_of"]


async def test_dedupe_one_handoff_per_stock_per_day(handoff_on, db_session_factory):
    first = await run_handoff(_final([_row(1, "RELIANCE")]), db_session_factory)
    again = await run_handoff(_final([_row(1, "RELIANCE")]), db_session_factory)
    assert len(first.created) == 1
    assert again.created == [] and again.skipped == [("RELIANCE", "already handed off today")]

    # A stock on both boards in one snapshot (it cannot be, but the board is data) goes once.
    both = await run_handoff(
        _final([_row(1, "TCS")], [_row(1, "TCS")], day=date(2026, 12, 7)), db_session_factory
    )
    assert both.created == [handoff_name("TCS", "2026-12-07")]
    assert both.skipped == [("TCS", "already handed off today")]

    # The next trading day is a new day.
    next_day = await run_handoff(
        _final([_row(1, "RELIANCE")], day=date(2026, 12, 7)), db_session_factory
    )
    assert next_day.created == [handoff_name("RELIANCE", "2026-12-07")]


async def test_with_no_llm_provider_nothing_is_handed_off(
    handoff_on, monkeypatch, db_session_factory
):
    monkeypatch.setattr(screener_handoff, "configured_llm_providers", lambda: [])
    result = await run_handoff(BOARD, db_session_factory)
    assert result.reason == NO_LLM and result.created == [] and result.skipped == []
    assert await _strategies(db_session_factory) == []


async def test_renaming_or_deleting_a_handoff_strategy_does_not_allow_a_repeat(
    handoff_on, db_session_factory
):
    first = await run_handoff(_final([_row(1, "RELIANCE")]), db_session_factory)
    assert len(first.created) == 1
    async with db_session_factory() as db:
        strategy = (await db.scalars(select(Strategy))).one()
        strategy.name = "my own name"
        await db.commit()
    again = await run_handoff(_final([_row(1, "RELIANCE")]), db_session_factory)
    assert again.created == [] and again.skipped == [("RELIANCE", "already handed off today")]


async def test_a_stock_the_daily_screener_already_took_today_is_skipped(
    handoff_on, db_session_factory
):
    async with db_session_factory() as db:
        db.add(Strategy(name=candidate_name("RELIANCE", "2026-12-04"), objective="daily"))
        await db.commit()
    result = await run_handoff(_final([_row(1, "RELIANCE"), _row(2, "TCS")]), db_session_factory)
    assert result.created == [handoff_name("TCS", "2026-12-04")]
    assert result.skipped == [("RELIANCE", "the daily Screener made one for it today")]


async def test_one_stocks_pipeline_failure_does_not_stop_the_rest(
    handoff_on, monkeypatch, db_session_factory
):
    real = screener_handoff.run_strategy_pipeline

    async def flaky(db, **kwargs):
        if "RELIANCE" in kwargs["name"]:
            raise RuntimeError("LLM router exhausted")
        return await real(db, **kwargs)

    monkeypatch.setattr(screener_handoff, "run_strategy_pipeline", flaky)
    result = await run_handoff(_final([_row(1, "RELIANCE"), _row(2, "TCS")]), db_session_factory)
    assert result.created == [handoff_name("TCS", "2026-12-04")]
    assert result.skipped == [("RELIANCE", "the strategy pipeline failed: LLM router exhausted")]
    async with db_session_factory() as db:
        failed = list(await db.scalars(select(AuditLog).where(AuditLog.action == FAILED_ACTION)))
    assert [a.details["symbol"] for a in failed] == ["RELIANCE"]
    assert failed[0].details["error"] == "LLM router exhausted" and failed[0].entity_id is None


# ---- no live path ----

# What would move a strategy on, or reach an order, if the hand-off named it.
STATUS_AND_ORDER_NAMES = {
    "place_order",
    "modify_order",
    "cancel_order",
    "promote_to_paper_trading",
    "approve_strategy_for_live_eligibility",
    "conditional_transition",
    "ApprovalGate",
    "StrategyStatus",
}


def test_the_handoff_never_names_an_order_method_or_a_status_change():
    tree = ast.parse(inspect.getsource(screener_handoff))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not names & STATUS_AND_ORDER_NAMES


async def test_a_handoff_reaches_no_order_approval_signal_or_subscription(
    handoff_on, monkeypatch, db_session_factory
):
    from src.brokers.resilient import ResilientBrokerAdapter
    from src.brokers.upstox import UpstoxAdapter
    from src.brokers.zerodha import ZerodhaKiteAdapter

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the hand-off reached a broker order method")

    for adapter in (ZerodhaKiteAdapter, UpstoxAdapter, ResilientBrokerAdapter):
        for method in ("place_order", "modify_order", "cancel_order"):
            if hasattr(adapter, method):
                monkeypatch.setattr(adapter, method, refuse)

    result = await run_handoff(BOARD, db_session_factory)
    assert len(result.created) == 3

    async with db_session_factory() as db:
        for model in (
            Order,
            Trade,
            LiveOrderIntent,
            LivePosition,
            LiveTradingSubscription,
            PaperFill,
            PaperPosition,
            PaperTradingSubscription,
            DailySignal,
            ApprovalRequest,
        ):
            count = await db.scalar(select(func.count()).select_from(model))
            assert count == 0, model.__tablename__
        statuses = set(await db.scalars(select(Strategy.status)))
        actions = set(await db.scalars(select(AuditLog.action)))
    assert statuses <= PIPELINE_STATUSES
    assert actions == {HANDOFF_ACTION}


# ---- the close job ----


async def test_the_close_job_hands_off_the_final_board_and_survives_a_failure(
    monkeypatch, db_session_factory
):
    from src.orchestration import screener_minute_scheduler as jobs

    finals: list[dict | None] = [BOARD]
    handed: list[Any] = []

    async def fake_close(redis, reader_factory, **_kwargs):
        return finals[0]

    async def fake_handoff(snapshot, session_factory):
        handed.append(snapshot)
        raise RuntimeError("database away")

    monkeypatch.setattr(jobs, "run_close", fake_close)
    monkeypatch.setattr(jobs, "run_handoff", fake_handoff)
    await jobs.close_job(object(), db_session_factory)  # does not raise
    assert handed == [BOARD]

    finals[0] = None  # not closed yet, or already closed: nothing to hand off
    await jobs.close_job(object(), db_session_factory)
    assert handed == [BOARD]
