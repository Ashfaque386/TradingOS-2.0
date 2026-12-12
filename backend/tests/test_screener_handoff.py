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
from src.brokers.base import OptionChainEntry, OptionContract, option_symbol
from src.core.config import get_settings
from src.engine.options_grounding import GroundedLeg, naked_options_scan
from src.engine.paper_trading.option_strategies import plan_entry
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
from src.models.strategy import InstrumentClass, Strategy, StrategyStatus
from src.models.strategy_version import StrategyVersion
from src.models.trade import Trade
from src.orchestration import screener_handoff
from src.orchestration.paper_trading import decide_order, enroll_in_paper_trading
from src.orchestration.screener import candidate_name
from src.orchestration.screener_handoff import (
    BEARISH_CONSTRUCTS,
    FAILED_ACTION,
    HANDOFF_ACTION,
    HANDOFF_ACTOR,
    HANDOFF_SPREAD_WIDTH,
    NO_BROKER,
    NO_LLM,
    bearish_option_legs,
    handoff_name,
    objective_for,
    pick_setups,
    refusal,
    run_handoff,
)
from src.orchestration.strategies import OptionLegPlan, run_strategy_pipeline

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
    assert "Direction: long." in text and "Direction: short" not in text


def test_a_bearish_objective_asks_for_a_short_with_a_known_worst_case_not_a_long():
    sbin = next(s for s in pick_setups(BOARD, 1) if s.side == "bearish")
    text = objective_for(sbin, "2026-12-04")
    assert "final bearish board of 2026-12-04: rank 1" in text
    assert "Direction: short." in text and "Direction: long" not in text
    assert "must not come back long-only" in text
    for construct in BEARISH_CONSTRUCTS:
        assert construct in text
    assert "no naked option" in text and "no short in the cash market" in text
    # The direction sentence comes after the disclaimer, before the approval line.
    assert text.index("not investment advice") < text.index("Direction: short")
    assert text.index("Direction: short") < text.index("approved like any other")


# ---- the bearish constructs are the paper engine's own ----
# Each construct the bearish objective names is one the paper engine opens on a SELL signal, and
# the option ones pass the naked-options scan; a bear put spread, which the objective does not
# ask for, is blocked by that scan. Contracts here are test data.

EXPIRY = date(2026, 12, 29)
PUT_CALL_STRIKES = [780.0, 790.0, 800.0, 810.0, 820.0]


def _sbin_chain() -> list[OptionContract]:
    return [
        OptionContract(
            option_symbol("SBIN", EXPIRY, strike, kind), "SBIN", EXPIRY, strike, kind, 750, 0.05
        )
        for strike in PUT_CALL_STRIKES
        for kind in ("CE", "PE")
    ]


def _grounded(plan) -> list[GroundedLeg]:
    return [
        GroundedLeg(
            option_type=leg.contract.option_type,
            strike=leg.contract.strike,
            expiry=leg.contract.expiry.isoformat(),
            action=leg.side,
            qty=leg.quantity,
            ltp=1.0,
            grounded=True,
        )
        for leg in plan.legs
    ]


def test_a_sell_signal_opens_a_short_in_a_futures_subscription():
    future = PaperTradingSubscription(
        symbol="SBIN",
        instrument_kind="future",
        contract_symbol="SBIN26DECFUT",
        contract_expiry=EXPIRY,
        lot_size=750,
        lots=1,
        initial_capital=100_000.0,
        position_size_pct=5.0,
    )
    assert decide_order(future, position_quantity=0, signal_type="SELL", tick_price=801.0) == (
        "sell",
        750,
    )
    # An equity subscription is long-only: the same signal from flat opens nothing.
    equity = PaperTradingSubscription(
        symbol="SBIN", instrument_kind="equity", initial_capital=100_000.0, position_size_pct=5.0
    )
    assert decide_order(equity, position_quantity=0, signal_type="SELL", tick_price=801.0) is None


def _shape(plan) -> list[tuple[str, float, str]]:
    return [(leg.contract.option_type, leg.contract.strike, leg.side) for leg in plan.legs]


def test_a_sell_signal_buys_a_put_or_opens_a_bear_call_spread_both_hedged():
    common = {"spot": 801.0, "contracts": _sbin_chain(), "today": DAY, "min_days": 3, "lots": 1}
    bought_put = plan_entry("long_option", "SELL", width=2, **common)
    assert _shape(bought_put) == [("PE", 800.0, "buy")]
    bear_call = plan_entry("vertical_spread", "SELL", width=2, **common)
    assert bear_call.direction == "bearish"
    assert _shape(bear_call) == [
        ("CE", 820.0, "buy"),
        ("CE", 800.0, "sell"),
    ]
    for plan in (bought_put, bear_call):
        assert naked_options_scan(_grounded(plan)).blocked is False


def test_a_bear_put_spread_is_not_asked_for_because_the_naked_scan_blocks_it():
    bear_put = [
        GroundedLeg("PE", 800.0, EXPIRY.isoformat(), "buy", 750, 9.0, True),
        GroundedLeg("PE", 780.0, EXPIRY.isoformat(), "sell", 750, 3.0, True),
    ]
    assert naked_options_scan(bear_put).blocked is True
    assert not any("put spread" in construct for construct in BEARISH_CONSTRUCTS)


# ---- real option legs for a bearish setup (phase g10) ----
# The contracts and prices are test data in the broker's own types; the legs must be the spread
# paper trading's planner picks, priced from the chain the broker returned, or none at all.

SBIN_PRICES = {780.0: 31.0, 790.0: 24.5, 800.0: 18.0, 810.0: 12.75, 820.0: 8.5}


class FakeChainReader:
    def __init__(self, contracts=None, prices=None, fail: Exception | None = None):
        self.contracts = _sbin_chain() if contracts is None else contracts
        self.prices = SBIN_PRICES if prices is None else prices
        self.fail = fail
        self.calls: list[tuple[str, ...]] = []

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]:
        self.calls.append(("contracts", underlying))
        if self.fail is not None:
            raise self.fail
        return [c for c in self.contracts if c.underlying == underlying]

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]:
        self.calls.append(("chain", underlying, expiry))
        return [
            OptionChainEntry(strike, f"{underlying}{strike:g}CE", None, price, None)
            for strike, price in self.prices.items()
        ]


async def test_a_bearish_setup_gets_the_paper_planners_bear_call_spread_at_real_prices():
    reader = FakeChainReader()

    outcome = await bearish_option_legs(reader, "SBIN", 801.0, DAY.isoformat())

    assert outcome.reason is None
    plan = outcome.plan
    assert (plan.underlying, plan.expiry) == ("SBIN", EXPIRY.isoformat())
    assert plan.legs == [
        {"option_type": "CE", "strike": 820.0, "action": "buy", "qty": 750},
        {"option_type": "CE", "strike": 800.0, "action": "sell", "qty": 750},
    ]
    assert plan.chain["strikes"][800.0] == {"ce_ltp": 18.0, "pe_ltp": None}
    assert "broker's option chain" in plan.source
    assert reader.calls == [("contracts", "SBIN"), ("chain", "SBIN", EXPIRY.isoformat())]
    # The same legs a default paper enrolment would open on a SELL signal.
    default_width = inspect.signature(enroll_in_paper_trading).parameters["spread_width"].default
    assert HANDOFF_SPREAD_WIDTH == default_width
    expected = plan_entry(
        "vertical_spread",
        "SELL",
        spot=801.0,
        contracts=_sbin_chain(),
        today=DAY,
        min_days=get_settings().paper_options_min_days_to_expiry,
        lots=1,
        width=default_width,
    )
    assert [(leg["strike"], leg["action"]) for leg in plan.legs] == [
        (leg.contract.strike, leg.side) for leg in expected.legs
    ]


async def _no_legs(reader, last_price=801.0) -> str:
    outcome = await bearish_option_legs(reader, "SBIN", last_price, DAY.isoformat())
    assert outcome.plan is None
    return outcome.reason


async def test_without_real_data_there_are_no_legs_and_the_reason_says_why():
    assert await _no_legs(None) == NO_BROKER
    for price in (None, 0.0):
        assert "no last price" in await _no_legs(FakeChainReader(), last_price=price)
    assert "lists no options" in await _no_legs(FakeChainReader(contracts=[]))
    # 820 is the highest strike: nothing two strikes above it to hedge with.
    assert "fit a bear call spread" in await _no_legs(FakeChainReader(), last_price=830.0)
    # An expiry too close to run (fewer than the minimum days): none fits either.
    near = [
        OptionContract(c.symbol, c.underlying, DAY, c.strike, c.option_type, 750, 0.05)
        for c in _sbin_chain()
    ]
    assert "fit a bear call spread" in await _no_legs(FakeChainReader(contracts=near))
    unpriced = await _no_legs(FakeChainReader(prices={**SBIN_PRICES, 820.0: None}))
    assert unpriced == "the broker's chain quotes no price for CE 820"
    unlisted = await _no_legs(FakeChainReader(prices={800.0: 18.0}))
    assert unlisted == "the broker's chain quotes no price for CE 820"
    failed = await _no_legs(FakeChainReader(fail=RuntimeError("token expired")))
    assert failed == "the option chain could not be read: token expired"


def test_the_objective_names_the_real_legs_when_there_are_some():
    sbin = next(s for s in pick_setups(BOARD, 1) if s.side == "bearish")
    plan = OptionLegPlan(
        underlying="SBIN",
        expiry="2026-12-29",
        legs=[
            {"option_type": "CE", "strike": 820.0, "action": "buy", "qty": 750},
            {"option_type": "CE", "strike": 800.0, "action": "sell", "qty": 750},
        ],
        chain={"strikes": {}},
        source="test",
    )
    text = objective_for(sbin, "2026-12-04", plan)
    assert (
        "a bear call credit spread expiring 2026-12-29, selling the 800 call and buying the 820 "
        "call, 750 each (one lot)."
    ) in text
    assert "fixed from the broker's chain" not in objective_for(sbin, "2026-12-04")


async def test_a_bearish_handoff_with_a_broker_is_an_options_strategy_with_real_legs(
    handoff_on, db_session_factory
):
    board = _final([_row(1, "RELIANCE")], [_row(1, "SBIN", last_price=801.0)])

    result = await run_handoff(board, db_session_factory, reader=FakeChainReader())

    assert result.created == [
        handoff_name("RELIANCE", "2026-12-04"),
        handoff_name("SBIN", "2026-12-04"),
    ]
    strategies = {s.name: s for s in await _strategies(db_session_factory)}
    sbin = strategies[handoff_name("SBIN", "2026-12-04")]
    reliance = strategies[handoff_name("RELIANCE", "2026-12-04")]
    assert sbin.instrument_class == InstrumentClass.OPTIONS.value
    assert reliance.instrument_class == InstrumentClass.EQUITY.value
    assert "selling the 800 call and buying the 820 call" in sbin.objective
    assert sbin.status in PIPELINE_STATUSES

    async with db_session_factory() as db:
        version = await db.scalar(
            select(StrategyVersion).where(StrategyVersion.strategy_id == sbin.id)
        )
        audits = {
            a.details["symbol"]: a
            for a in await db.scalars(select(AuditLog).where(AuditLog.action == HANDOFF_ACTION))
        }
    legs = version.options_legs
    assert (legs["underlying"], legs["expiry"]) == ("SBIN", EXPIRY.isoformat())
    assert legs["chain_source"] == "the broker's option chain, read on 2026-12-04"
    assert [
        (leg["strike"], leg["action"], leg["ltp"], leg["grounded"]) for leg in legs["legs"]
    ] == [
        (820.0, "buy", 8.5, True),
        (800.0, "sell", 18.0, True),
    ]
    assert legs["naked_scan_blocked"] is False
    assert audits["SBIN"].details["instrument_class"] == InstrumentClass.OPTIONS.value
    assert audits["SBIN"].details["option_legs"] is None


async def test_a_bearish_handoff_whose_chain_has_no_price_stays_equity_and_says_why(
    handoff_on, db_session_factory
):
    board = _final([], [_row(1, "SBIN", last_price=801.0)])
    reader = FakeChainReader(prices={**SBIN_PRICES, 800.0: None})

    result = await run_handoff(board, db_session_factory, reader=reader)

    assert result.created == [handoff_name("SBIN", "2026-12-04")]
    (sbin,) = await _strategies(db_session_factory)
    assert sbin.instrument_class == InstrumentClass.EQUITY.value
    async with db_session_factory() as db:
        audit = await db.scalar(select(AuditLog).where(AuditLog.action == HANDOFF_ACTION))
    assert audit.details["option_legs"] == "the broker's chain quotes no price for CE 800"


async def test_option_legs_are_refused_for_a_strategy_outside_the_options_class(
    db_session_factory,
):
    plan = OptionLegPlan("SBIN", "2026-12-29", [], {"strikes": {}}, "test")
    async with db_session_factory() as db:
        with pytest.raises(ValueError, match="not in the options class"):
            await run_strategy_pipeline(
                db, name="x", objective="y", created_by=HANDOFF_ACTOR, option_plan=plan
            )
    assert await _strategies(db_session_factory) == []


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
    assert "Direction: short." in sbin.objective
    assert "Direction: long." in next(s for s in strategies if "TCS" in s.name).objective
    # No broker connected: no chain to take SBIN's legs from, so it stays in the equity class
    # (never the pipeline's placeholder NIFTY legs); the instrument is chosen at paper enrolment.
    assert {s.instrument_class for s in strategies} == {InstrumentClass.EQUITY.value}

    async with db_session_factory() as db:
        audits = list(await db.scalars(select(AuditLog).where(AuditLog.action == HANDOFF_ACTION)))
    assert len(audits) == 3
    assert {a.actor for a in audits} == {HANDOFF_ACTOR}
    by_symbol = {a.details["symbol"]: a for a in audits}
    assert by_symbol["SBIN"].details["board"] == "bearish"
    assert by_symbol["SBIN"].entity_id == str(sbin.id)
    assert by_symbol["RELIANCE"].details["board_as_of"] == BOARD["as_of"]
    assert by_symbol["SBIN"].details["option_legs"] == NO_BROKER
    assert by_symbol["RELIANCE"].details["option_legs"] is None  # a long never asks for legs
    assert {a.details["instrument_class"] for a in audits} == {InstrumentClass.EQUITY.value}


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


async def test_the_pipelines_options_path_reaches_no_order_or_subscription_either(
    monkeypatch, db_session_factory
):
    """The options path of the pipeline the hand-off calls (legs grounded, naked scan) stops where
    the equity path does: a bearish objective asking for option constructs moves nothing on."""
    from src.brokers.resilient import ResilientBrokerAdapter
    from src.brokers.upstox import UpstoxAdapter
    from src.brokers.zerodha import ZerodhaKiteAdapter

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the options path reached a broker order method")

    for adapter in (ZerodhaKiteAdapter, UpstoxAdapter, ResilientBrokerAdapter):
        for method in ("place_order", "modify_order", "cancel_order"):
            if hasattr(adapter, method):
                monkeypatch.setattr(adapter, method, refuse)

    sbin = next(s for s in pick_setups(BOARD, 1) if s.side == "bearish")
    async with db_session_factory() as db:
        strategy, version = await run_strategy_pipeline(
            db,
            name=handoff_name("SBIN", "2026-12-04"),
            objective=objective_for(sbin, "2026-12-04"),
            instrument_class=InstrumentClass.OPTIONS.value,
            created_by=HANDOFF_ACTOR,
        )
    assert version.options_legs is not None  # the options branch really ran
    # With no real chain given, the placeholder legs say what they are.
    # With no real chain given, no legs are made up: the version says so and is blocked.
    assert version.options_legs["legs"] == []
    assert version.options_legs["naked_scan_blocked"] is True
    assert version.sandbox_passed is False
    assert strategy.status in PIPELINE_STATUSES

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
        assert set(await db.scalars(select(Strategy.status))) <= PIPELINE_STATUSES


# ---- the close job ----


async def test_the_close_job_hands_off_the_final_board_and_survives_a_failure(
    monkeypatch, db_session_factory
):
    from src.orchestration import screener_minute_scheduler as jobs

    finals: list[dict | None] = [BOARD]
    handed: list[Any] = []

    async def fake_close(redis, reader_factory, **_kwargs):
        return finals[0]

    async def fake_handoff(snapshot, session_factory, *, reader):
        handed.append(snapshot)
        readers.append(reader)
        raise RuntimeError("database away")

    readers: list[Any] = []
    broker = object()
    monkeypatch.setattr(jobs, "reader_factory", lambda: broker)

    monkeypatch.setattr(jobs, "run_close", fake_close)
    monkeypatch.setattr(jobs, "run_handoff", fake_handoff)
    await jobs.close_job(object(), db_session_factory)  # does not raise
    assert handed == [BOARD]
    assert readers == [broker]  # the configured broker, for a bearish setup's real legs

    finals[0] = None  # not closed yet, or already closed: nothing to hand off
    await jobs.close_job(object(), db_session_factory)
    assert handed == [BOARD]
