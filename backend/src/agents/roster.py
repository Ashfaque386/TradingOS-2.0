"""Executable capabilities for the fixed 24-agent roster (Build Spec §7.1,
§7.2). This is a *separate* concept from src/gateway/schema.py's per-agent
`skills` grants (the Skill Registry, §16, enforced in src/agents/tools):

- Capabilities here are which LangGraph pipeline nodes (src/agents/graph.py)
  and other structural, domain-level operations an agent is wired to. Fixed
  at code level — a plain dict, never inserted/edited through the Gateway or
  any DB row, exactly like src/gateway/roster.ROSTER itself.
- Skills (src/agents/tools/registry.py) are the separately-grantable,
  config-driven Skill Registry entries (market-data-read, notification-send,
  etc.) an agent may invoke — those grants ARE Gateway-config-editable
  (AgentDefaultsConfig.skills / AgentEntryConfig.skills, already built in
  Phase 1) because granting/revoking a skill is an operational decision, not
  a change to what role the agent plays in the pipeline.

Every agent id used as a key below must be one of the fixed roster's 24 ids
(asserted at import time) — this module cannot silently drift from
src/gateway/roster.ROSTER.
"""

from src.gateway.roster import ROSTER_IDS

# One entry per pipeline node (src/agents/graph.py's 13 nodes) plus a few
# operational, non-pipeline capabilities for the remaining roster agents.
AGENT_CAPABILITIES: dict[str, frozenset[str]] = {
    "ceo-agent": frozenset({"graph.ceo_kickoff", "graph.ceo_final_review"}),
    "ceo-chat-interface": frozenset({"chat-interface"}),
    "market-analyst": frozenset({"graph.market_analysis", "market-data-read"}),
    "news-agent": frozenset({"research_scaffold_news"}),
    "sentiment-agent": frozenset({"research_scaffold_sentiment"}),
    "strategy-generator": frozenset({"graph.strategy_generation"}),
    "options-strategy-agent": frozenset({"graph.options_strategy", "option-chain-read"}),
    "python-code-generator": frozenset({"graph.code_generation"}),
    "python-validator": frozenset({"graph.code_validation"}),
    "backtesting-agent": frozenset({"graph.backtesting"}),
    "optimization-agent": frozenset({"graph.optimization"}),
    "evaluator": frozenset({"graph.evaluation"}),
    "risk-manager": frozenset({"graph.risk_assessment", "portfolio-status-read"}),
    "compliance-agent": frozenset({"graph.compliance_check"}),
    "audit-agent": frozenset({"audit-log-read"}),
    "deployment-agent": frozenset({"graph.deployment"}),
    "portfolio-manager-agent": frozenset({"portfolio-status-read"}),
    "memory-agent": frozenset({"graph.memory_ingest"}),
    "data-ingestion-agent": frozenset({"market-data-read", "option-chain-read"}),
    "scheduler-agent": frozenset({"schedule-manage"}),
    "notification-agent": frozenset({"notification-send"}),
    "skill-registry-manager": frozenset({"skill-registry-manage"}),
    "execution-agent": frozenset({"order-execute"}),
    "paper-trading-engine": frozenset({"paper-order-execute"}),
    # Phase 19 additions -- docs/phase19-audit.md. None are pipeline nodes;
    # each runs on its own schedule (src/orchestration/screener_scheduler.py,
    # post_trade_review_scheduler.py, investor_reporting_scheduler.py) the
    # same way data-ingestion-agent and notification-agent already do.
    "screener-agent": frozenset({"instrument-screen"}),
    # fundamentals-agent/valuation-agent/macro-agent read what the G28 fetches stored, through
    # the skills of the same names (src/agents/tools/company_data.py); each says what is missing
    # rather than estimating it.
    "fundamentals-agent": frozenset({"fundamentals-read"}),
    "valuation-agent": frozenset({"valuation-read"}),
    "macro-agent": frozenset({"macro-calendar-read"}),
    "post-trade-review-agent": frozenset({"trade-review-write"}),
    "investor-reporting-agent": frozenset({"investor-report-generate"}),
}

assert (
    set(AGENT_CAPABILITIES) == ROSTER_IDS
), "AGENT_CAPABILITIES must have exactly one entry per fixed-roster agent id"


def capabilities_for(agent_id: str) -> frozenset[str]:
    return AGENT_CAPABILITIES.get(agent_id, frozenset())


def agent_has_capability(agent_id: str, capability: str) -> bool:
    return capability in capabilities_for(agent_id)


# The 13 LangGraph pipeline nodes (Build Spec §7.2), in the order they were
# specified, mapped to the roster agent that owns each node's logic. graph.py
# builds its node list from this so the two never drift apart. Node names
# are suffixed "_step" where they'd otherwise collide with a
# TradingOSGraphState field name of the same underlying concept (LangGraph
# forbids a node name equal to a state schema key).
PIPELINE_NODE_AGENTS: tuple[tuple[str, str], ...] = (
    ("ceo_kickoff", "ceo-agent"),
    ("market_analysis_step", "market-analyst"),
    ("strategy_generation", "strategy-generator"),
    ("options_strategy", "options-strategy-agent"),
    ("code_generation", "python-code-generator"),
    ("compliance_check", "compliance-agent"),
    ("code_validation", "python-validator"),
    ("backtesting", "backtesting-agent"),
    ("evaluation", "evaluator"),
    ("optimization", "optimization-agent"),
    ("risk_assessment_step", "risk-manager"),
    ("deployment", "deployment-agent"),
    ("memory_ingest", "memory-agent"),
)

assert len(PIPELINE_NODE_AGENTS) == 13, "Build Spec §7.2 pipeline has exactly 13 nodes"

# These agents read data fetched from outside (gap G28): company results from NSE's integrated
# filings, macro figures from MOSPI and RBI (src/data/fundamentals.py, src/data/macro.py). Whether
# each has any yet is worked out from what is stored (src/agents/data_sources.py), and Agent
# Fleet says plainly when one has none, rather than showing a made-up number or an empty panel.
DATA_FED_AGENTS: frozenset[str] = frozenset(
    {"fundamentals-agent", "valuation-agent", "macro-agent"}
)

assert DATA_FED_AGENTS <= ROSTER_IDS, "DATA_FED_AGENTS must only name real roster agents"


# What each agent does for the trading desk on a trading day, in the decision log under its name
# (src.orchestrator.loop and .trading for the desk's steps, src.orchestrator.agent_work for the jobs
# around it). An agent missing here works only when a person asks: the strategy pipeline, the chat,
# the skill registry. Agents > Team shows "worked today", "idle today" or "on request" from this.
DAILY_TASKS: dict[str, str] = {
    "ceo-agent": "Writes the day's plan when the stocks are chosen.",
    "screener-agent": "Chooses the stocks to watch from the first 15 minutes' turnover.",
    "market-analyst": "Watches each stock's setups and sets each trade's stop and target.",
    "backtesting-agent": "Replays each setup on past days for its odds after costs.",
    "options-strategy-agent": "Chooses the shares, the future or the option trade that fits.",
    "portfolio-manager-agent": "Sizes each trade within the position cap and the most it may lose.",
    "risk-manager": "Checks each entry against the day's risk budget and the risk gate.",
    "execution-agent": "Places the paper orders and manages each trade to its exit.",
    "scheduler-agent": "Moves the desk through its states and writes the day's summary.",
    "news-agent": "Reads company announcements on the watched stocks.",
    "data-ingestion-agent": "Repairs the price history, keeps the day's bars and the F&O list.",
    "notification-agent": "Asks for a broker sign-in when needed and sends the daily summary.",
    "macro-agent": "Keeps the NSE and economic calendars, and notes today's events in the plan.",
    "fundamentals-agent": "Notes the watched stocks that filed results since the last session.",
    "post-trade-review-agent": "Checks the day's closed trades for mistakes, by rule.",
    "evaluator": "Reviews the day's report in words.",
    "memory-agent": "Keeps each day's lesson for the next reviews and the CEO chat.",
    "optimization-agent": "Runs the evening research, with ideas of its own, and proposes changes.",
    "audit-agent": "Checks the audit log against its archive.",
    "investor-reporting-agent": "Writes the weekly investor report on Mondays.",
}

assert set(DAILY_TASKS) <= ROSTER_IDS, "DAILY_TASKS may only name fixed-roster agent ids"
