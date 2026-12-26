"""The largest position a trade may take: one number for the size step and for the risk gate.

The size step (src.orchestrator.trading) and the gate, on its own (src.engine.risk.compliance),
both refuse a position over a share of the capital. That share is the approved "Largest position"
(Settings > Risk limits), and never over the approved "Ceiling for the largest position",
whatever is stored for the first. Until 25 December 2026 the gate kept its own fixed 10%: approving
a larger position would have made it refuse every trade sized to the approval.
"""

from src.core.config import get_settings
from src.engine.risk.compliance import ReferenceTableRegulatoryDataProvider

__all__ = ["largest_position_pct", "regulatory_provider"]


def largest_position_pct() -> float:
    """Read at each use, so an applied change holds from the next order on."""
    s = get_settings()
    return min(s.orchestrator_max_position_pct, s.orchestrator_position_ceiling_pct)


def regulatory_provider() -> ReferenceTableRegulatoryDataProvider:
    return ReferenceTableRegulatoryDataProvider(default_position_limit_pct=largest_position_pct())
