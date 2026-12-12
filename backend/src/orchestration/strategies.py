"""Strategy pipeline driver (Build Spec §9): objective -> generated code ->
static validation -> sandbox execution -> (options only) leg grounding +
naked-options scan -> Backtesting, then an approval-gated promotion to
PaperTrading.

Code generation goes through the LLM router (src.agents.llm_router,
Phase 3) with the same "real call, honest deterministic fallback when no
provider is reachable" posture used throughout this codebase -- this
sandbox has no provider keys/egress, so every generated module here comes
from the fallback path, clearly logged as such.

The one transition this module treats specially is Backtesting ->
PaperTrading: it goes through src.orchestration.transitions.
conditional_transition() with an ApprovalGate (Phase 2's generic approvals
mechanism, built exactly for this concrete case) rather than a plain
UPDATE. That's what makes it provably unbypassable (see
tests/test_orchestration_strategies.py) -- every other status write in
this module is a plain, sequential, non-gated pipeline advance.

Build Spec §8's correlation constraint is layered on top of that same
`promote_to_paper_trading` entrypoint: if the strategy's most recent
COMPLETED backtest (Phase 5) has daily returns on record, they're checked
against a Nifty 50 benchmark (src.engine.risk.correlation_constraint)
*before* conditional_transition is even attempted -- a breach never
touches the approval-gated transition at all. A strategy with no completed
backtest returns yet has nothing to evaluate (never fabricated), so the
check is a no-op for it, same as Phase 4's own tests that promote a
strategy with no Phase 5 backtest ever attached. The exact same
`evaluate_correlation_constraint` function is also called from
src.orchestration.risk_gate's per-tick order-intent gate -- deliberately
one function, two call sites, not two implementations that could drift
apart (Build Spec §8 flags this as a gap a prior build left open).

PaperTrading -> LiveEligible (Build Spec §12.1/§12.2) is the second and
last approval-gated transition in this module, added in Phase 9:
`approve_strategy_for_live_eligibility` mirrors `promote_to_paper_trading`
exactly -- a domain-specific gate (here, Phase 6's Go-Live Readiness Gate,
re-evaluated fresh against caller-supplied metrics, never trusted from an
earlier call) checked *before* the same `conditional_transition` +
`ApprovalGate` primitive, never a separate bespoke check. This is the
"one-time-per-strategy human sign-off" Build Spec §12.1 requires before
`src.orchestration.live_trading.LiveExecutionPipeline` will generate a
single order intent for the strategy -- necessary but never sufficient:
every individual intent still needs its own per-intent approval on top of
this one-time strategy-level sign-off (Build Spec §12.2).
"""

from __future__ import annotations

import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pandas as pd
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.agents.llm_router import LlmRouter, LlmRouterExhaustedError, get_llm_router
from src.core.config import get_settings
from src.engine.options_grounding import (
    GroundedLeg,
    ground_option_legs,
    naked_options_scan,
)
from src.engine.risk.correlation_constraint import (
    DEFAULT_CORRELATION_THRESHOLD,
    NiftyBenchmarkProvider,
    evaluate_correlation_constraint,
    make_fake_nifty_benchmark,
)
from src.engine.risk.go_live_gate import GoLiveReadinessInput, evaluate_go_live_readiness
from src.engine.sandbox.factory import SandboxRuntime, get_default_sandbox_runtime
from src.engine.sandbox.types import SandboxLimits
from src.engine.validation import validate_strategy_code
from src.memory.lessons import (
    AgentMemory,
    format_lessons_block,
    quote,
    quote_errors,
    recall_lessons,
    record_lesson,
)
from src.models.backtest_run import BacktestRun, BacktestStatus
from src.models.strategy import InstrumentClass, Strategy, StrategyStatus
from src.models.strategy_version import StrategyVersion
from src.notifications.dispatch import notify
from src.notifications.types import AlertLevel
from src.orchestration.prompt_versions import get_active_prompt_content
from src.orchestration.transitions import ApprovalGate, conditional_transition

PROMOTION_TRANSITION_TYPE = "backtesting_to_papertrading"
LIVE_ELIGIBILITY_TRANSITION_TYPE = "papertrading_to_liveeligible"


class CorrelationConstraintBreachedError(Exception):
    """Raised by promote_to_paper_trading when the strategy's backtest
    returns are correlated with the Nifty 50 benchmark beyond the
    constraint threshold -- promotion is refused before the approval-gated
    transition is even attempted."""

    def __init__(self, strategy_id: uuid.UUID, correlation: float, threshold: float):
        self.strategy_id = strategy_id
        self.correlation = correlation
        self.threshold = threshold
        super().__init__(
            f"strategy {strategy_id} backtest returns are correlated {correlation:.4f} "
            f"with the Nifty 50 benchmark, exceeding the {threshold:.4f} constraint -- "
            "promotion refused"
        )


class GoLiveGateNotPassedError(Exception):
    """Raised by approve_strategy_for_live_eligibility when the supplied
    readiness metrics don't satisfy ALL four Go-Live Readiness Gate
    conditions (Build Spec §8/§12) -- sign-off is refused before the
    approval-gated transition is even attempted, the same "domain gate
    before the generic transition primitive" shape as
    CorrelationConstraintBreachedError above."""

    def __init__(self, strategy_id: uuid.UUID, reasons: list[str]):
        self.strategy_id = strategy_id
        self.reasons = reasons
        super().__init__(
            f"strategy {strategy_id} does not pass the Go-Live Readiness Gate: "
            + "; ".join(reasons)
        )


_FALLBACK_CODE_TEMPLATE = '''\
def run_backtest(data, config):
    """Deterministic fallback strategy body (Build Spec §9's fixed
    run_backtest(data, config) -> dict contract) -- used when no LLM
    provider answered.

    Objective: {objective_summary}
    """
    trades = len(data) if hasattr(data, "__len__") else 0
    return {{"trades": trades, "sharpe": 1.0, "max_drawdown": 0.1}}
'''


def _fallback_code(objective: str) -> str:
    # Kept short enough that "    Objective: {summary}" (the longest line
    # this template produces) never trips ruff's E501 line-length check --
    # the fallback code has to pass the same static validation as any
    # real generated module.
    summary = objective.replace('"', "'").replace("\n", " ")[:70]
    return _FALLBACK_CODE_TEMPLATE.format(objective_summary=summary)


async def generate_strategy_code(
    objective: str,
    *,
    router: LlmRouter | None = None,
    db: AsyncSession | None = None,
    memory: AgentMemory | None = None,
) -> str:
    task_prompt = f"Write a run_backtest(data, config) -> dict implementation for: {objective}"
    # Phase 19 (docs/phase19-audit.md Part 2.2): the real effect of
    # activating a prompt version for "python-code-generator". `db` is
    # optional -- callers with no DB session available (none exist today,
    # but kept honest for any future one) get exactly the prior behavior.
    if db is not None:
        active_prompt = await get_active_prompt_content(db, "python-code-generator")
        if active_prompt:
            task_prompt = f"{active_prompt}\n\n{task_prompt}"
    # Agent long-term memory: how earlier code for similar objectives failed,
    # after the task so its framing still leads (nothing is added -- the prompt
    # is byte-for-byte what it was -- when memory is off or has nothing to say).
    task_prompt += format_lessons_block(await recall_lessons(memory, objective))

    router = router or get_llm_router()
    try:
        result = await router.complete(agent_id="python-code-generator", prompt=task_prompt)
        return result.text
    except LlmRouterExhaustedError:
        return _fallback_code(objective)


async def create_strategy(
    db: AsyncSession,
    *,
    name: str,
    objective: str,
    instrument_class: str = InstrumentClass.EQUITY.value,
    created_by: str | None = None,
) -> Strategy:
    strategy = Strategy(
        name=name,
        objective=objective,
        instrument_class=instrument_class,
        status=StrategyStatus.IDEATION.value,
        created_by=created_by,
    )
    db.add(strategy)
    await db.commit()
    await db.refresh(strategy)
    return strategy


async def _next_version_number(db: AsyncSession, strategy_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.coalesce(func.max(StrategyVersion.version_number), 0) + 1).where(
            StrategyVersion.strategy_id == strategy_id
        )
    )
    return result.scalar_one()


# What an options-class strategy records when no real legs were given (phase g11: never placeholder
# legs priced from a stand-in chain).
NO_LEGS = "no real option chain was read"


@dataclass(frozen=True)
class OptionLegPlan:
    """Option legs taken from a real chain (src.orchestration.option_legs): the legs, the chain
    that priced them and where that chain came from."""

    underlying: str
    expiry: str
    legs: list[dict[str, Any]]
    chain: dict[str, Any]
    source: str


async def create_version_with_validation(
    db: AsyncSession,
    strategy: Strategy,
    code: str,
    *,
    created_by: str | None = None,
) -> StrategyVersion:
    validation = validate_strategy_code(code)
    version_number = await _next_version_number(db, strategy.id)

    version = StrategyVersion(
        strategy_id=strategy.id,
        version_number=version_number,
        code=code,
        static_validation_passed=validation.passed,
        static_validation_errors=validation.errors or None,
        created_by=created_by,
    )
    db.add(version)

    # Coding once code exists at all; Ideation is "no code yet" only.
    if strategy.status == StrategyStatus.IDEATION.value:
        await db.execute(
            update(Strategy)
            .where(Strategy.id == strategy.id, Strategy.status == StrategyStatus.IDEATION.value)
            .values(status=StrategyStatus.CODING.value)
        )
        strategy.status = StrategyStatus.CODING.value

    await db.commit()
    await db.refresh(version)
    return version


async def run_version_in_sandbox(
    db: AsyncSession,
    strategy: Strategy,
    version: StrategyVersion,
    *,
    data: list[Any] | dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    sandbox_runtime: SandboxRuntime | None = None,
    scratch_dir: Path | None = None,
    option_plan: OptionLegPlan | None = None,
    option_legs_reason: str | None = None,
) -> StrategyVersion:
    if option_plan is not None and strategy.instrument_class != InstrumentClass.OPTIONS.value:
        raise ValueError("option legs were given for a strategy that is not in the options class")
    if not version.static_validation_passed:
        raise ValueError(
            f"strategy version {version.id} failed static validation "
            f"({version.static_validation_errors!r}); refusing to run it in the sandbox"
        )

    settings = get_settings()
    runtime = sandbox_runtime or get_default_sandbox_runtime()
    scratch = scratch_dir or Path(tempfile.gettempdir()) / "tradingos-sandbox" / str(version.id)
    data_dir = Path(settings.data_lake_path)

    result = runtime.execute(
        version.code,
        params={"data": data if data is not None else [], "config": config or {}},
        scratch_dir=scratch,
        data_dir=data_dir,
        limits=SandboxLimits(
            cpu_seconds=settings.sandbox_cpu_seconds,
            memory_bytes=settings.sandbox_memory_bytes,
            timeout_seconds=settings.sandbox_default_timeout_seconds,
        ),
    )

    version.sandbox_passed = result.success
    version.sandbox_result = {
        "success": result.success,
        "result": result.result,
        "error": result.error,
        "duration_seconds": result.duration_seconds,
    }

    if strategy.instrument_class == InstrumentClass.OPTIONS.value:
        if option_plan is None:
            # No legs from a real chain: none are made up. The version records why, and the
            # naked-options scan's verdict blocks it, as it blocks legs that cannot be grounded.
            version.options_legs = {
                "underlying": None,
                "expiry": None,
                "chain_source": None,
                "legs": [],
                "naked_scan_blocked": True,
                "naked_scan_reasons": [f"no option legs: {option_legs_reason or NO_LEGS}"],
            }
            version.sandbox_passed = False
        else:
            version.sandbox_passed = _record_option_legs(version, option_plan) and bool(
                version.sandbox_passed
            )

    # Backtesting once a version has statically validated code and has at
    # least attempted a sandbox run -- regardless of the run's own
    # pass/fail (a failing backtest is still "in Backtesting", same as a
    # failing test run doesn't kick a PR back out of "in review").
    if strategy.status == StrategyStatus.CODING.value:
        await db.execute(
            update(Strategy)
            .where(Strategy.id == strategy.id, Strategy.status == StrategyStatus.CODING.value)
            .values(status=StrategyStatus.BACKTESTING.value)
        )
        strategy.status = StrategyStatus.BACKTESTING.value

    await db.commit()
    await db.refresh(version)
    return version


async def remember_code_failure(
    memory: AgentMemory | None, objective: str, version: StrategyVersion
) -> None:
    """Record how a generated version failed, if it did -- the one thing this
    pipeline can truthfully teach (see src/memory/lessons.py). Whether code
    passes static validation, and whether its smoke run completes in the
    sandbox, depend on the code alone, so those are facts the system can vouch
    for. Nothing about how a version *performs* is recorded: no backtest or
    paper result carries a record of whether its data was real.

    Deliberately not lessons: the naked-options scan blocking a version (the
    legs come from the broker's chain or are absent, never written by the model,
    so there is nothing for it to learn), and an infrastructure fault in the sandbox
    (those raise out of `run_version_in_sandbox`; they say nothing about the
    code). At most one lesson per call: a version that failed static validation
    never reached the sandbox."""
    if memory is None:
        return
    head = f"Objective {quote(objective)!r}: the generated code"
    if not version.static_validation_passed:
        text = (
            f"{head} failed static validation: "
            f"{quote_errors(version.static_validation_errors) or 'no detail'}."
        )
        event = "static_validation_failed"
    else:
        # `sandbox_result['success']` is the code's own run; `sandbox_passed`
        # is also cleared by the naked-options scan, which is not a code failure.
        sandbox = version.sandbox_result or {}
        if sandbox.get("success") is not False:
            return
        text = (
            f"{head} failed its sandbox smoke run (called with empty data): "
            f"{quote(str(sandbox.get('error') or 'no detail'))}."
        )
        event = "sandbox_failed"
    await record_lesson(
        memory,
        text,
        {
            "event": event,
            "source": "strategy_pipeline",
            "strategy_id": str(version.strategy_id),
            "version": version.version_number,
        },
    )


def _record_option_legs(version: StrategyVersion, plan: OptionLegPlan) -> bool:
    """Grounds `plan`'s legs on its chain, scans them, and records both on the version. True when
    the naked-options scan lets them through."""
    grounded = ground_option_legs(
        plan.legs, underlying=plan.underlying, expiry=plan.expiry, chain=plan.chain
    )
    scan = naked_options_scan(grounded)
    version.options_legs = {
        "underlying": plan.underlying,
        "expiry": plan.expiry,
        "chain_source": plan.source,
        "legs": [_leg_to_dict(leg) for leg in grounded],
        "naked_scan_blocked": scan.blocked,
        "naked_scan_reasons": scan.reasons,
    }
    return not scan.blocked


def _leg_to_dict(leg: GroundedLeg) -> dict[str, Any]:
    return {
        "option_type": leg.option_type,
        "strike": leg.strike,
        "expiry": leg.expiry,
        "action": leg.action,
        "qty": leg.qty,
        "ltp": leg.ltp,
        "grounded": leg.grounded,
    }


async def run_strategy_pipeline(
    db: AsyncSession,
    *,
    name: str,
    objective: str,
    instrument_class: str = InstrumentClass.EQUITY.value,
    created_by: str | None = None,
    router: LlmRouter | None = None,
    sandbox_runtime: SandboxRuntime | None = None,
    memory: AgentMemory | None = None,
    option_plan: OptionLegPlan | None = None,
    option_legs_reason: str | None = None,
) -> tuple[Strategy, StrategyVersion]:
    """The synchronous, one-shot "submit an objective, get a strategy back"
    entrypoint (mirrors Phase 2/3's own "create and drive to completion"
    endpoints) -- create -> generate -> validate -> (if valid) sandbox run
    -> (if options) ground legs + naked scan. Never raises for a strategy
    that fails validation or the sandbox -- that's a normal, inspectable
    outcome (version.static_validation_passed / .sandbox_passed), not an
    exception; it only raises for a genuine infra failure.

    With `memory`, the objective's earlier lessons go into the code-generation
    prompt and a failure of the generated code is remembered
    (`remember_code_failure`); without it, nothing changes.

    An options-class strategy records `option_plan`'s legs, grounded on its real chain and scanned;
    without one it records no legs, `option_legs_reason` saying why, and is blocked by the scan's
    verdict (phase g11: no placeholder legs priced from a stand-in chain).
    """
    if option_plan is not None and instrument_class != InstrumentClass.OPTIONS.value:
        raise ValueError("option legs were given for a strategy that is not in the options class")
    strategy = await create_strategy(
        db, name=name, objective=objective, instrument_class=instrument_class, created_by=created_by
    )
    code = await generate_strategy_code(objective, router=router, db=db, memory=memory)
    version = await create_version_with_validation(db, strategy, code, created_by=created_by)

    if version.static_validation_passed:
        version = await run_version_in_sandbox(
            db,
            strategy,
            version,
            sandbox_runtime=sandbox_runtime,
            option_plan=option_plan,
            option_legs_reason=option_legs_reason,
        )

    await remember_code_failure(memory, objective, version)
    return strategy, version


async def _latest_completed_backtest_returns(
    db: AsyncSession, strategy_id: uuid.UUID
) -> pd.Series[Any] | None:
    version_result = await db.execute(
        select(StrategyVersion.id)
        .where(StrategyVersion.strategy_id == strategy_id)
        .order_by(StrategyVersion.version_number.desc())
        .limit(1)
    )
    version_id = version_result.scalar_one_or_none()
    if version_id is None:
        return None

    run_result = await db.execute(
        select(BacktestRun)
        .where(
            BacktestRun.strategy_version_id == version_id,
            BacktestRun.status == BacktestStatus.COMPLETED,
        )
        .order_by(BacktestRun.created_at.desc())
        .limit(1)
    )
    run = run_result.scalar_one_or_none()
    if run is None or not run.daily_returns:
        return None

    index = pd.DatetimeIndex([pd.Timestamp(ts) for ts, _ in run.daily_returns])
    values: list[float] = [value for _, value in run.daily_returns]
    return pd.Series(values, index=index)


async def promote_to_paper_trading(
    db: AsyncSession,
    strategy_id: uuid.UUID,
    *,
    benchmark_provider: NiftyBenchmarkProvider | None = None,
    correlation_threshold: float = DEFAULT_CORRELATION_THRESHOLD,
) -> bool:
    """Backtesting -> PaperTrading, gated by Phase 2's generic approvals
    mechanism (src.orchestration.transitions.conditional_transition +
    ApprovalGate) -- the concrete case that primitive was built for. No
    other function in this codebase performs this transition any other
    way; see tests/test_orchestration_strategies.py for the unbypassability
    proof (a second, independently-written caller of conditional_transition
    with the same gate is blocked identically).

    Layered on top: Build Spec §8's correlation constraint (module
    docstring). `benchmark_provider` defaults to a deterministic seeded
    fake Nifty 50 series (the real index feed is a Phase 10 concern) so the
    check is genuinely active by default, not opt-in -- pass a real
    provider once Phase 10 ships one.
    """
    returns = await _latest_completed_backtest_returns(db, strategy_id)
    if returns is not None:
        # _latest_completed_backtest_returns always builds this Series with
        # a real pd.DatetimeIndex (see its own construction) -- pandas-stubs
        # erases the index dtype from Series' own generic type regardless.
        index = cast(pd.DatetimeIndex, returns.index)
        provider = benchmark_provider or make_fake_nifty_benchmark(index, seed=0)
        result = evaluate_correlation_constraint(
            returns, provider.daily_returns(), threshold=correlation_threshold
        )
        if result.breached:
            # CorrelationCheckResult only sets breached=True on the branch
            # that also computes a real `corr` float (see its own
            # evaluate_correlation_constraint) -- every breached=False path
            # sets correlation=None instead.
            assert result.correlation is not None
            raise CorrelationConstraintBreachedError(
                strategy_id, result.correlation, correlation_threshold
            )

    return await conditional_transition(
        db,
        table=Strategy.__table__,
        id_column=Strategy.id,
        row_id=strategy_id,
        status_column=Strategy.status,
        from_status=StrategyStatus.BACKTESTING.value,
        to_status=StrategyStatus.PAPER_TRADING.value,
        approval=ApprovalGate(
            subject_type="strategy",
            subject_id=str(strategy_id),
            transition_type=PROMOTION_TRANSITION_TYPE,
        ),
    )


async def approve_strategy_for_live_eligibility(
    db: AsyncSession,
    strategy_id: uuid.UUID,
    *,
    readiness_input: GoLiveReadinessInput,
) -> bool:
    """PaperTrading -> LiveEligible (Build Spec §12.1's "one-time-per-
    strategy human sign-off"). Two gates, both required, neither
    sufficient alone:

    1. The Go-Live Readiness Gate (src.engine.risk.go_live_gate,
       Phase 6) -- re-evaluated fresh against `readiness_input` every
       call, never a cached "it passed once" flag, so a strategy that
       regresses (e.g. a live/backtest win-rate divergence that widens)
       cannot ride an earlier pass.
    2. An already-approved ApprovalRequest for this exact transition
       (Phase 2's generic mechanism, via conditional_transition's own
       `approval=` check) -- the actual human sign-off action.

    Once this returns True, `src.orchestration.live_trading`'s
    LiveExecutionPipeline is permitted to generate order intents for this
    strategy -- but per Build Spec §12.2, that is necessary, never
    sufficient: every individual intent it generates still needs its own
    separate per-intent approval before anything reaches a broker.
    """
    result = evaluate_go_live_readiness(readiness_input)
    if not result.eligible:
        raise GoLiveGateNotPassedError(strategy_id, result.reasons)

    # The deterministic gate passing is itself the notable event (Build
    # Spec §18's "go-live gate passes") -- fired here, independent of
    # whether the separate, already-approved-ApprovalRequest check below
    # also happens to succeed on this same call.
    await notify(
        AlertLevel.GO_LIVE,
        title="Go-Live Readiness Gate passed",
        body=f"Strategy {strategy_id} satisfied all Go-Live Readiness Gate conditions",
        details={"strategy_id": str(strategy_id)},
    )

    return await conditional_transition(
        db,
        table=Strategy.__table__,
        id_column=Strategy.id,
        row_id=strategy_id,
        status_column=Strategy.status,
        from_status=StrategyStatus.PAPER_TRADING.value,
        to_status=StrategyStatus.LIVE_ELIGIBLE.value,
        approval=ApprovalGate(
            subject_type="strategy",
            subject_id=str(strategy_id),
            transition_type=LIVE_ELIGIBILITY_TRANSITION_TYPE,
        ),
    )
