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
        check = upstox_cross_check_source()
    if check is None and (check := kite_cross_check_source()) is not None:
        check_name = KITE_CROSS_CHECK_SOURCE
    try:
        async with session_factory() as db:
            return await refresh_universe(
                db,
                sources=source,
                cross_check_source=check,
                cross_check_name=check_name,
                today=moment.astimezone(IST).date(),
                now=moment,
            )
    except Exception:  # noqa: BLE001 - tried again tomorrow; the Screener keeps the list it has
        logger.exception("fo_universe.job_failed")
        return None
    finally:
        if owned and isinstance(source, NseUniverseSources):
            await source.__aexit__(None, None, None)
