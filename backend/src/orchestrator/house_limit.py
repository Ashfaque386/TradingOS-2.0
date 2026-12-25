"""The risk gate's position limit, as the orchestrator hands it to the gate.

The gate refuses, on its own, a position over a share of the capital (src.engine.risk.compliance).
That share is the approved "Largest position" (Settings > Risk limits), so the size step and the
gate hold to one number. Until 25 December 2026 the gate kept its own fixed 10%: approving a larger
position would have made it refuse every trade sized to the approval.

It never goes past MAX_POSITION_CEILING_PCT, whatever value is stored.
"""

from src.core.config import get_settings
from src.engine.risk.compliance import ReferenceTableRegulatoryDataProvider
from src.orchestration.risk_limit_catalog import MAX_POSITION_CEILING_PCT

__all__ = ["regulatory_provider"]


def regulatory_provider() -> ReferenceTableRegulatoryDataProvider:
    """Read at each check, so an applied change holds from the next order on."""
    approved = get_settings().orchestrator_max_position_pct
    return ReferenceTableRegulatoryDataProvider(
        default_position_limit_pct=min(approved, MAX_POSITION_CEILING_PCT)
    )
