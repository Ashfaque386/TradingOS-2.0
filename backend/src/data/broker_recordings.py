"""Upstox's quote answer, recorded as the broker sent it, so the field carrying the exchange's own
timestamp can be settled from real payloads (gap G17).

`brokers.base._exchange_time` read nothing for Upstox until real answers settled which field is the
exchange's (its documented fields disagreed, and guessing is how a stale price gets acted on).
Two recordings settled it (`last_trade_time`, 2026-12-08; tests/fixtures/upstox_quotes): one with
the market open and one after the close (a stamp from a previous day is the case the age guard
exists for). They used to need
someone at the keyboard at the right times (`scripts/record_broker_quote.py`); now the app makes
them itself, at about 10:30 and 15:50 IST on trading days while Upstox is connected, until it has
one of each. They hold the instrument key, the request path and the response body, never a token,
and are kept beside the backups (`<backups>/broker_recordings/`).
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import structlog

from src.brokers.base import BrokerCredentials
from src.brokers.upstox import UpstoxAdapter
from src.data.nse_calendar import is_nse_trading_day
from src.engine.paper_trading.market_hours import IST, is_market_open_ist

logger = structlog.get_logger(__name__)

ENDPOINT = "/market-quote/quotes"
RECORD_SYMBOLS = ("INFY", "RELIANCE")
RECORDINGS_DIR = "broker_recordings"
_ID_FORMAT = "%Y%m%dT%H%M%SZ"

Session = Literal["open", "closed"]


async def record_quotes(
    adapter: UpstoxAdapter, symbols: list[str] | tuple[str, ...], *, now: datetime
) -> dict[str, Any]:
    """The recording: when it was made, whether the NSE session was open, and per symbol the
    instrument key asked for and the response body untouched."""
    responses: dict[str, Any] = {}
    for symbol in symbols:
        key, body = await adapter.raw_quote(symbol)
        responses[symbol] = {"instrument_key": key, "response": body}
    return {
        "broker": "upstox",
        "endpoint": ENDPOINT,
        "captured_at_utc": now.astimezone(UTC).isoformat(),
        "nse_session_open": is_market_open_ist(now),
        "quotes": responses,
    }


@dataclass(frozen=True, slots=True)
class Recording:
    name: str
    session: Session
    captured_at: datetime
    size_bytes: int


def list_recordings(root: Path) -> list[Recording]:
    """Newest first."""
    if not root.is_dir():
        return []
    found: list[Recording] = []
    for path in root.glob("upstox-*-*.json"):
        _, session, stamp = path.stem.split("-", 2)
        if session not in ("open", "closed"):
            continue
        try:
            captured = datetime.strptime(stamp, _ID_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            continue
        found.append(Recording(path.name, session, captured, path.stat().st_size))  # type: ignore[arg-type]
    return sorted(found, key=lambda r: r.captured_at, reverse=True)


def still_needed(root: Path) -> set[Session]:
    have = {r.session for r in list_recordings(root)}
    return {s for s in ("open", "closed") if s not in have}  # type: ignore[misc]


async def record_if_needed(
    root: Path,
    credentials: BrokerCredentials | None,
    *,
    now: datetime | None = None,
    adapter: UpstoxAdapter | None = None,
) -> Path | None:
    """Makes the recording this moment can give (open or after the close) if none of that kind
    exists yet, on a trading day, with Upstox connected. Returns the file written, or None."""
    moment = now or datetime.now(UTC)
    if not is_nse_trading_day(moment.astimezone(IST).date()):
        return None
    session: Session = "open" if is_market_open_ist(moment) else "closed"
    if session not in still_needed(root):
        return None
    if credentials is None or credentials.token_status != "valid":  # nosec B105: a status label, not a secret
        logger.info("broker_recordings.upstox_not_connected", session=session)
        return None
    upstox = adapter or UpstoxAdapter(credentials)
    recording = await record_quotes(upstox, RECORD_SYMBOLS, now=moment)
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"upstox-{session}-{moment.astimezone(UTC).strftime(_ID_FORMAT)}.json"
    target.write_text(json.dumps(recording, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    logger.info("broker_recordings.recorded", file=target.name, session=session)
    return target
