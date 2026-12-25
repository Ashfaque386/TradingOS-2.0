"""The risk limits that can be staged, with what each one is and what it may be set to.

`risk_limits` stores whatever value was last applied for a name; this says which names exist,
what the value is when nothing has been applied, the range a proposed value must be in, and
whether anything reads the limit. A name outside the catalog cannot be staged, so the console's
list and the engine's reads cannot drift apart.
"""

from dataclasses import dataclass

__all__ = [
    "MAX_DRAWDOWN_LIMIT",
    "MAX_POSITION_CEILING_PCT",
    "RISK_LIMIT_CATALOG",
    "RiskLimitSpec",
    "limit_spec",
]

MAX_DRAWDOWN_LIMIT = "max_drawdown_pct"
WS_LATENCY_LIMIT = "ws_latency_ms"
# The largest position that can be approved, and the most the risk gate ever lets through
# (src.orchestrator.house_limit): the operator's ceiling, 25 December 2026.
MAX_POSITION_CEILING_PCT = 25.0


@dataclass(frozen=True, slots=True)
class RiskLimitSpec:
    name: str
    label: str
    description: str
    unit: str
    default: float
    minimum: float
    maximum: float
    # False: nothing reads this limit yet, so changing it changes nothing. Said, not hidden.
    enforced: bool
    # The Settings field the applied value is set on (src.core.config), for a limit the engine
    # reads from its settings: the orchestrator's money limits. None: read from the table.
    setting: str | None = None


RISK_LIMIT_CATALOG: tuple[RiskLimitSpec, ...] = (
    RiskLimitSpec(
        name=MAX_DRAWDOWN_LIMIT,
        label="Max drawdown",
        description="The fall from the highest equity, in percent, that trips the kill switch.",
        unit="%",
        default=15.0,
        minimum=0.5,
        maximum=100.0,
        enforced=True,
    ),
    RiskLimitSpec(
        name="orchestrator_capital",
        label="Playbooks' capital",
        description=(
            "The account the playbooks trade, paper or live. The size of a trade and the "
            "largest position are worked out from it."
        ),
        unit="₹",
        default=500_000.0,
        minimum=10_000.0,
        maximum=1e10,
        enforced=True,
        setting="orchestrator_capital",
    ),
    RiskLimitSpec(
        name="orchestrator_max_loss_per_trade",
        label="Most a trade may lose",
        description=(
            "The loss at the stop, costs included. A trade is sized so it cannot lose more."
        ),
        unit="₹",
        default=2_500.0,
        minimum=100.0,
        maximum=1e8,
        enforced=True,
        setting="orchestrator_max_loss_per_trade",
    ),
    RiskLimitSpec(
        name="orchestrator_max_daily_loss",
        label="Most a day may lose",
        description=(
            "The losses at the stops of the day's entries together. No new entry once it is used "
            "up; exits are never blocked by it."
        ),
        unit="₹",
        default=7_500.0,
        minimum=100.0,
        maximum=1e9,
        enforced=True,
        setting="orchestrator_max_daily_loss",
    ),
    RiskLimitSpec(
        name="orchestrator_max_position_pct",
        label="Largest position",
        description=(
            "The most one trade may hold, as a share of the playbooks' capital: a stock or a "
            "future at its full value, an option structure at what it can lose."
        ),
        unit="%",
        default=10.0,
        minimum=1.0,
        maximum=MAX_POSITION_CEILING_PCT,
        enforced=True,
        setting="orchestrator_max_position_pct",
    ),
    RiskLimitSpec(
        name=WS_LATENCY_LIMIT,
        label="Slowest live price",
        description="For a check on late prices that is not built yet, so it changes nothing.",
        unit="ms",
        default=100.0,
        minimum=1.0,
        maximum=60_000.0,
        enforced=False,
    ),
)

_BY_NAME = {spec.name: spec for spec in RISK_LIMIT_CATALOG}


def limit_spec(name: str) -> RiskLimitSpec | None:
    return _BY_NAME.get(name)
