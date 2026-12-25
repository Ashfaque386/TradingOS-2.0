"""Whether the agents that read fetched data have any yet (gap G28).

The fundamentals and valuation agents need company results (src/data/fundamentals.py); the macro
agent needs a released figure or a dated event (src/data/macro.py). Until the first fetch stores
something, or for a deployment whose watchlists name no share, the Agents page says the agent has
no data rather than show an empty panel as if it were loading.
"""

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.company_fundamentals import CompanyFundamentals
from src.models.macro import MacroEvent, MacroIndicator


async def agents_without_data(db: AsyncSession) -> frozenset[str]:
    has_results = (await db.execute(select(exists().select_from(CompanyFundamentals)))).scalar()
    has_macro = (
        await db.execute(
            select(exists().select_from(MacroIndicator) | exists().select_from(MacroEvent))
        )
    ).scalar()
    missing: set[str] = set()
    if not has_results:
        missing |= {"fundamentals-agent", "valuation-agent"}
    if not has_macro:
        missing.add("macro-agent")
    return frozenset(missing)
