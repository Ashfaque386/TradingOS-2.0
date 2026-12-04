"""The two data-quality checks that need a connected broker (gap G17), made by the app.

- Upstox's quote recordings (src/data/broker_recordings.py): the app records them itself on
  trading days while Upstox is connected; these routes list them and hand one over.
- The brokers' daily closes compared (src/data/broker_comparison.py): where Zerodha's and
  Upstox's histories for one symbol disagree, and the days the disagreement steps.
"""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse

from src.api.schemas import (
    BrokerComparisonResponse,
    BrokerRecordingResponse,
    BrokerRecordingsResponse,
    DayDifferenceResponse,
    RatioStepResponse,
)
from src.brokers.base import BrokerAdapter, BrokerRequestError
from src.brokers.factory import build_broker_adapter
from src.core.config import get_settings
from src.core.rbac import Role, register_policy, require_role
from src.data.broker_comparison import compare_closes
from src.data.broker_recordings import RECORDINGS_DIR, list_recordings, still_needed
from src.engine.paper_trading.market_hours import IST
from src.engine.risk.circuit_breaker import BrokerServerError
from src.models.user import User
from src.security.secrets_store import SecretsStoreError, get_secrets_store

router = APIRouter(prefix="/market-data", tags=["market-data"])

register_policy("GET", "/api/v1/market-data/broker-recordings", roles=list(Role))
register_policy("GET", "/api/v1/market-data/broker-recordings/{name}", roles=list(Role))
register_policy("GET", "/api/v1/market-data/broker-comparison", roles=list(Role))

_NAME = re.compile(r"^upstox-(open|closed)-\d{8}T\d{6}Z\.json$")
COMPARED_BROKERS = ("zerodha", "upstox")


def recordings_root() -> Path:
    return Path(get_settings().postgres_backup_path) / RECORDINGS_DIR


@router.get("/broker-recordings")
async def list_broker_recordings(
    _current_user: User = Depends(require_role),
) -> BrokerRecordingsResponse:
    root = recordings_root()
    return BrokerRecordingsResponse(
        recordings=[
            BrokerRecordingResponse(
                name=r.name, session=r.session, captured_at=r.captured_at, size_bytes=r.size_bytes
            )
            for r in list_recordings(root)
        ],
        still_needed=sorted(still_needed(root)),
    )


@router.get("/broker-recordings/{name}")
async def download_broker_recording(
    name: str, _current_user: User = Depends(require_role)
) -> FileResponse:
    """One recording as it was written (no credentials in it). Only names the recorder makes."""
    path = recordings_root() / name
    if not _NAME.match(name) or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such recording.")
    return FileResponse(path, media_type="application/json", filename=name)


def get_comparison_adapters() -> dict[str, BrokerAdapter]:
    """Both brokers' adapters, from the stored credentials; fewer than two when one is missing.
    A dependency so tests can hand in their own."""
    try:
        store = get_secrets_store()
    except SecretsStoreError:
        return {}
    adapters: dict[str, BrokerAdapter] = {}
    for broker in COMPARED_BROKERS:
        credentials = store.get_credentials(broker)
        if credentials is not None and credentials.token_status == "valid":  # nosec B105: a status label, not a secret
            adapters[broker] = build_broker_adapter(broker, credentials)
    return adapters


async def _closes(adapter: BrokerAdapter, symbol: str, start: Any, end: Any) -> dict[Any, float]:
    candles = await adapter.get_historical_candles(symbol, "day", start, end)
    return {c.timestamp.astimezone(IST).date(): float(c.close) for c in candles}


@router.get("/broker-comparison")
async def compare_broker_closes(
    symbol: str = Query(min_length=1, max_length=32, pattern=r"^[A-Z0-9&_\-]+$"),
    days: int = Query(400, ge=30, le=2000),
    adapters: dict[str, BrokerAdapter] = Depends(get_comparison_adapters),
    _current_user: User = Depends(require_role),
) -> BrokerComparisonResponse:
    """Zerodha's and Upstox's daily closes for `symbol` over the last `days`: how many days
    differ, by how much at most, and each day the ratio between them steps (where one broker's
    corporate-action adjustment differs from the other's). Up to yesterday: Upstox's daily history
    stops there."""
    missing = [b for b in COMPARED_BROKERS if b not in adapters]
    if missing:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Both brokers must be connected with a current token to compare them; not connected: "
            + ", ".join(missing)
            + ". Sign in to them in Settings > Brokers.",
        )
    end = datetime.now(UTC).astimezone(IST).date() - timedelta(days=1)
    start = end - timedelta(days=days)
    try:
        zerodha, upstox = await asyncio.gather(
            _closes(adapters["zerodha"], symbol, start, end),
            _closes(adapters["upstox"], symbol, start, end),
        )
    except (BrokerRequestError, BrokerServerError, httpx.HTTPError) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"A broker refused: {exc}") from exc
    result = compare_closes(zerodha, upstox)
    return BrokerComparisonResponse(
        symbol=symbol,
        start=start,
        end=end,
        days_compared=result.days_compared,
        days_differing=result.days_differing,
        max_difference_pct=result.max_difference_pct,
        only_zerodha=result.only_first,
        only_upstox=result.only_second,
        steps=[
            RatioStepResponse(day=s.day, ratio_before=s.ratio_before, ratio_after=s.ratio_after)
            for s in result.steps
        ],
        largest=[
            DayDifferenceResponse(
                day=d.day,
                zerodha_close=d.first_close,
                upstox_close=d.second_close,
                difference_pct=d.difference_pct,
            )
            for d in result.largest
        ],
    )
