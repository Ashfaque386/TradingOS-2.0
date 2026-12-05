"""Strict, versioned state for the 13-node LangGraph pipeline (Build Spec
§7.2, src/agents/graph.py). extra="forbid" makes every node's read/write
surface exactly the fields declared here -- an ad hoc extra key a node
tries to set is a validation error, not a silent addition. state_version
exists so a later phase changing this shape has an explicit migration
point rather than an implicit one.

Every node function (src/agents/graph.py) returns a partial dict of the
fields it changed, not a whole new TradingOSGraphState -- that's the
LangGraph idiom (the compiled graph applies each node's returned dict as an
update over the running state) and lets `node_log` accumulate correctly
across the run.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TradingOSGraphState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state_version: int = 1
    objective: str
    run_id: str | None = None

    ceo_brief: dict[str, Any] | None = None
    market_analysis: dict[str, Any] | None = None
    strategy: dict[str, Any] | None = None
    options_legs: dict[str, Any] | None = None
    generated_code: str | None = None
    compliance_verdict: dict[str, Any] | None = None
    validation_result: dict[str, Any] | None = None
    validation_attempts: int = 0
    backtest_metrics: dict[str, Any] | None = None
    evaluation_verdict: dict[str, Any] | None = None
    optimization_result: dict[str, Any] | None = None
    risk_assessment: dict[str, Any] | None = None
    deployment_result: dict[str, Any] | None = None

    rejection_count: int = 0
    node_log: list[str] = Field(default_factory=list)

    # Phase 19 (docs/phase19-audit.md Part 2.2): agent_id -> that agent's
    # real ACTIVE PromptVersion content, resolved once by the caller
    # (src.api.routes.agents.run_pipeline_endpoint, which has DB access;
    # run_pipeline itself deliberately stays DB-independent) before the
    # graph runs. Empty for any agent with no activated version -- the
    # real, common case -- in which the LLM-backed nodes keep using their
    # existing hardcoded prompt exactly as before this field existed.
    active_prompts: dict[str, str] = Field(default_factory=dict)

    # Lessons recalled from agent long-term memory (src.memory) for this
    # run's objective, resolved once up front by run_pipeline -- empty when
    # memory is unconfigured, unreachable, or has nothing similar yet, the
    # honest common case, in which every prompt is exactly what it was
    # before memory existed.
    memory_context: list[str] = Field(default_factory=list)
    # The macro calendar and newest released figures (src.agents.tools.company_data.macro_snapshot),
    # read by the caller: run_pipeline itself stays independent of the database.
    macro_context: dict[str, Any] | None = None
