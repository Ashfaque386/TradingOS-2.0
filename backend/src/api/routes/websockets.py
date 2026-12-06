"""Real-time WebSocket channels (Build Spec §18/Phase 13 frontend wiring):
`activity-feed`, `agent-logs`, `organization-events`, `sign-off-queue`,
`ticks` -- the exact channel names the frontend's own build handoff notes
(`docs/TradingOS_v0_Frontend_Prompt_Pack.md` §"After v0") specify.

Each channel is backed by whatever real mechanism already exists for that
data, not a new parallel event-logging system invented for this phase:

- `activity-feed` / `agent-logs`: both poll the same real, single source
  of truth -- the append-only, hash-chained `audit_log` table (Build Spec
  §19) that every mutating action in this codebase already writes to via
  `src.audit.service.write_audit_entry`. They are two names for the same
  underlying stream (the frontend's own mock-data mapping table groups
  them under one row: "Activity feed, agent status"), not two
  independently-modeled systems -- a DB poll, not Redis pub/sub, so a
  browser that reconnects a few seconds late never silently misses a row
  the way a pub/sub subscriber would.
- `organization-events`: real Redis pub/sub, already published by
  `src.orchestration.events.emit()` on every orchestration node/task
  event (`organization-events:{run_id}`) -- genuinely wired since Phase 2,
  simply never had a WebSocket consumer until now. `psubscribe`s across
  every run when no `run_id` query param is given (the Overview page's
  organization-wide feed), or one run's own channel when scoped (the
  Mission Control task drawer's per-run activity log).
- `sign-off-queue`: polls `GET /approvals` (strategy promotion/live-
  eligibility sign-off, unchanged) on each tick. Its `intents` field is
  now always `[]` -- Phase 18 removed the per-order human-approval gate
  entirely, so no `LiveOrderIntent` is ever `pending_approval` again; the
  field stays on the wire shape rather than being a breaking payload
  change, but nothing populates it. See `_signoff_snapshot`'s own
  comment.
- `ticks`: `redis.xread(..., block=...)` against the real per-symbol
  Redis Stream Phase 7 already writes to (`src.engine.paper_trading.
  tick_feed`), blocking-polled rather than sleep-looped so a new tick is
  forwarded within one round trip of being written, not up to a whole
  poll interval late.
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.api.schemas import ApprovalRequestResponse
from src.api.ws_auth import authenticate_websocket
from src.api.ws_lifetime import serve_until_client_leaves
from src.core.db import get_db, get_session_factory
from src.core.redis_client import get_redis
from src.engine.paper_trading.tick_feed import tick_stream_key
from src.models.approval_request import ApprovalRequest, ApprovalStatus
from src.models.audit_log import AuditLog
from src.orchestration.pipeline_events import channel_for

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/ws", tags=["websockets"])

_AUDIT_POLL_INTERVAL_SECONDS = 1.5
_AUDIT_INITIAL_BACKFILL_ROWS = 30
_SIGNOFF_POLL_INTERVAL_SECONDS = 2.0


def _audit_row_to_dict(row: AuditLog) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "sequence": row.sequence,
        "actor": row.actor,
        "action": row.action,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "details": row.details,
        "created_at": row.created_at.isoformat(),
    }


async def _stream_audit_log(
    websocket: WebSocket, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    async with session_factory() as db:
        backfill = (
            (
                await db.execute(
                    select(AuditLog)
                    .order_by(AuditLog.sequence.desc())
                    .limit(_AUDIT_INITIAL_BACKFILL_ROWS)
                )
            )
            .scalars()
            .all()
        )
    last_sequence = backfill[0].sequence if backfill else 0
    await websocket.send_json(
        {"type": "backfill", "events": [_audit_row_to_dict(row) for row in reversed(backfill)]}
    )

    while True:
        await asyncio.sleep(_AUDIT_POLL_INTERVAL_SECONDS)
        async with session_factory() as db:
            new_rows = (
                (
                    await db.execute(
                        select(AuditLog)
                        .where(AuditLog.sequence > last_sequence)
                        .order_by(AuditLog.sequence)
                    )
                )
                .scalars()
                .all()
            )
        for row in new_rows:
            last_sequence = row.sequence
            await websocket.send_json({"type": "event", "event": _audit_row_to_dict(row)})


@router.websocket("/activity-feed")
async def activity_feed_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> None:
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()
    try:
        await serve_until_client_leaves(websocket, _stream_audit_log(websocket, session_factory))
    except WebSocketDisconnect:
        pass


@router.websocket("/agent-logs")
async def agent_logs_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> None:
    """Same real source as `/activity-feed` -- see module docstring."""
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()
    try:
        await serve_until_client_leaves(websocket, _stream_audit_log(websocket, session_factory))
    except WebSocketDisconnect:
        pass


async def _forward_pubsub(websocket: WebSocket, pubsub: PubSub) -> None:
    async for message in pubsub.listen():
        if message["type"] != "pmessage":
            continue
        try:
            payload = json.loads(message["data"])
        except (TypeError, ValueError):
            continue
        await websocket.send_json({"type": "event", "event": payload})


@router.websocket("/organization-events")
async def organization_events_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> None:
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()

    run_id_param = websocket.query_params.get("run_id")
    pattern = f"organization-events:{run_id_param}" if run_id_param else "organization-events:*"

    pubsub = redis.pubsub()
    try:
        await pubsub.psubscribe(pattern)
        await serve_until_client_leaves(websocket, _forward_pubsub(websocket, pubsub))
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.punsubscribe(pattern)
        # redis-py's own PubSub.aclose() has no type annotations.
        await pubsub.aclose()  # type: ignore[no-untyped-call]


@router.websocket("/agent-pipeline-events")
async def agent_pipeline_events_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> None:
    """Phase 19 Finding #1: each step of a LangGraph pipeline run as it
    happens (`src.orchestration.pipeline_events`), optionally filtered to one
    run with `?run_id=`. Same shape and auth as `/organization-events`; that
    channel carries the Phase 2 task-graph engine's events and this one
    carries the agent pipeline's -- two different run systems."""
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()

    run_id_param = websocket.query_params.get("run_id")
    pattern = channel_for(run_id_param) if run_id_param else channel_for("*")

    pubsub = redis.pubsub()
    try:
        await pubsub.psubscribe(pattern)
        await serve_until_client_leaves(websocket, _forward_pubsub(websocket, pubsub))
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.punsubscribe(pattern)
        # redis-py's own PubSub.aclose() has no type annotations.
        await pubsub.aclose()  # type: ignore[no-untyped-call]


async def _signoff_snapshot(db: AsyncSession) -> dict[str, Any]:
    approvals = (
        (
            await db.execute(
                select(ApprovalRequest)
                .where(ApprovalRequest.status == ApprovalStatus.PENDING)
                .order_by(ApprovalRequest.created_at)
            )
        )
        .scalars()
        .all()
    )
    return {
        "type": "snapshot",
        "server_time": datetime.now(UTC).isoformat(),
        "approvals": [
            json.loads(ApprovalRequestResponse.model_validate(a).model_dump_json())
            for a in approvals
        ],
        # Phase 18 removed the per-order human-approval gate -- no
        # LiveOrderIntent is ever "pending_approval" anymore, so this is
        # always empty, not a query that happens to return nothing.
        "intents": [],
    }


@router.websocket("/sign-off-queue")
async def sign_off_queue_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> None:
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()
    try:
        while True:
            async with session_factory() as session:
                snapshot = await _signoff_snapshot(session)
            await websocket.send_json(snapshot)
            await asyncio.sleep(_SIGNOFF_POLL_INTERVAL_SECONDS)
    except WebSocketDisconnect:
        pass


async def _stream_ticks(websocket: WebSocket, redis: Redis, symbol: str) -> None:
    stream_key = tick_stream_key(symbol)
    last_id = "$"  # only ticks published after this connection opens
    while True:
        response = await redis.xread({stream_key: last_id}, block=2000, count=100)
        if not response:
            continue
        for _stream, entries in response:
            for entry_id, fields in entries:
                last_id = entry_id
                await websocket.send_json(
                    {
                        "symbol": symbol,
                        "price": float(fields["price"]),
                        "timestamp_ms": int(fields["timestamp_ms"]),
                    }
                )


@router.websocket("/ticks")
async def ticks_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> None:
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return

    symbol = websocket.query_params.get("symbol")
    if not symbol:
        await websocket.close(code=1008, reason="missing symbol query param")
        return

    await websocket.accept()
    try:
        await serve_until_client_leaves(websocket, _stream_ticks(websocket, redis, symbol))
    except WebSocketDisconnect:
        pass


_SCREENER_POLL_INTERVAL_SECONDS = 2.0


async def _stream_screener(websocket: WebSocket, redis: Redis) -> None:
    """The minute Screener's board (src.orchestration.screener_minute): the latest on connect,
    then each new one as the minute job writes it, and the status whenever it changes (switched
    off, broker disconnected, market closed). Polled like the sign-off queue: a board a minute
    needs no push machinery, and a client that reconnects late still gets the latest."""
    from dataclasses import asdict

    from src.orchestration.screener_minute import DISCLAIMER, current_status, latest_snapshot

    last_as_of: str | None = None
    last_final: bool | None = None
    last_status: dict[str, Any] | None = None
    while True:
        status = {**asdict(current_status()), "disclaimer": DISCLAIMER}
        if status != last_status:
            last_status = status
            await websocket.send_json({"type": "status", "status": status})
        snapshot = await latest_snapshot(redis)
        if snapshot is not None and (
            snapshot.get("as_of") != last_as_of or snapshot.get("final") != last_final
        ):
            last_as_of, last_final = snapshot.get("as_of"), snapshot.get("final")
            await websocket.send_json({"type": "board", "board": snapshot})
        await asyncio.sleep(_SCREENER_POLL_INTERVAL_SECONDS)


@router.websocket("/screener")
async def screener_ws(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> None:
    user = await authenticate_websocket(websocket, db, redis)
    if user is None:
        return
    await websocket.accept()
    try:
        await serve_until_client_leaves(websocket, _stream_screener(websocket, redis))
    except WebSocketDisconnect:
        pass
