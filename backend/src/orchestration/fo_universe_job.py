"""The daily F&O universe refresh (src/data/fo_universe.py), before the market opens.

Runs once a day and once shortly after startup, and only while `fo_universe_fetch` is on. The
cross-check runs against Upstox's public instrument master when Upstox is connected (the file is
public, but a deployment that does not use Upstox has no reason to download it); otherwise against
Kite's NFO instrument dump while a Kite session is valid (it needs the session's token). Neither
connected: no cross-check, and the page says so.
"""

from datetime import datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.brokers.upstox_instruments import get_instruments
from src.core.config import get_settings
from src.data.fo_universe import (
    CROSS_CHECK_SOURCE,
    CrossCheckSource,
    NseUniverseSources,
    RefreshOutcome,
    UniverseSources,
    refresh_universe,
)
from src.engine.paper_trading.market_hours import IST
from src.security.secrets_store import SecretsStoreError, get_secrets_store

logger = structlog.get_logger(__name__)

FO_UNIVERSE_JOB_ID = "fo_universe_refresh"
FO_UNIVERSE_HOUR_IST, FO_UNIVERSE_MINUTE_IST = 8, 20


KITE_CROSS_CHECK_SOURCE = "Kite NFO instrument dump"


def kite_cross_check_source() -> CrossCheckSource | None:
    """The futures in Kite's NFO instrument dump, while a Kite session is valid; None otherwise.
    Read-only: it downloads the instrument list, nothing else."""
    try:
        credentials = get_secrets_store().get_credentials("zerodha")
    except SecretsStoreError:
        return None
    if credentials is None or credentials.token_status != "valid":  # nosec B105 -- a status label
        return None
    from src.brokers.zerodha import ZerodhaKiteAdapter  # only when Kite is the one connected

    return ZerodhaKiteAdapter(credentials).futures_underlyings


def upstox_cross_check_source() -> CrossCheckSource | None:
    """The futures in Upstox's instrument master, when Upstox is connected; None otherwise."""
    try:
        if get_secrets_store().get_credentials("upstox") is None:
            return None
    except SecretsStoreError:
        return None
    return get_instruments().futures_underlyings


def connected_cross_check() -> tuple[CrossCheckSource | None, str]:
    """What the list can be checked against now: Upstox's file, or Kite's with a valid session."""
    check = upstox_cross_check_source()
    if check is None and (check := kite_cross_check_source()) is not None:
        return check, KITE_CROSS_CHECK_SOURCE
    return check, CROSS_CHECK_SOURCE


def refresh_in_words(outcome: RefreshOutcome) -> str:
    """What a refresh did, in a sentence for the agent's log and the Settings page."""
    if not outcome.listed:
        return f"Could not refresh the F&O list: {'; '.join(outcome.problems)}."
    said = [f"Read NSE's F&O list: {outcome.listed} stocks and indices"]
    change = outcome.change
    if change is not None:
        lots = [f"{lot.symbol} {lot.before} to {lot.after}" for lot in change.lots]
        for words, named in (
            ("new", change.added),
            ("no longer listed", change.dropped),
            ("lot sizes changed", lots),
        ):
            if named:
                more = f" and {len(named) - 12} more" if len(named) > 12 else ""
                said.append(f"{words}: {', '.join(named[:12])}{more}")
    if len(said) == 1:
        said.append("nothing changed")
    problem = f" Not everything could be read: {'; '.join(outcome.problems)}." * bool(
        outcome.problems
    )
    return "; ".join(said) + "." + problem


async def credit_refresh(
    session_factory: async_sessionmaker[AsyncSession] | None, outcome: RefreshOutcome
) -> None:
    """The refresh, under the data ingestion agent's name in the day's log."""
    from src.orchestrator import agent_work

    await agent_work.record(
        session_factory,
        "data-ingestion-agent",
        "fo_list",
        "refreshed" if outcome.listed else "failed",
        refresh_in_words(outcome),
    )


async def run_fo_universe_job(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    sources: UniverseSources | None = None,
    cross_check_source: CrossCheckSource | None = None,
    now: datetime | None = None,
) -> RefreshOutcome | None:
    """Refreshes the universe; None when downloading is off. Never raises."""
    if get_settings().fo_universe_fetch != "on":
        return None
    moment = now or datetime.now(IST)
    owned = sources is None
    source = sources or NseUniverseSources()
    check, check_name = cross_check_source, CROSS_CHECK_SOURCE
    if check is None:
        check, check_name = connected_cross_check()
    try:
        async with session_factory() as db:
            outcome = await refresh_universe(
                db,
                sources=source,
                cross_check_source=check,
                cross_check_name=check_name,
                today=moment.astimezone(IST).date(),
                now=moment,
            )
        await credit_refresh(session_factory, outcome)
        return outcome
    except Exception:  # noqa: BLE001 - tried again tomorrow; the Screener keeps the list it has
        logger.exception("fo_universe.job_failed")
        return None
    finally:
        if owned and isinstance(source, NseUniverseSources):
            await source.__aexit__(None, None, None)
