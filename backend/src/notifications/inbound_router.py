"""Routes a verified inbound channel message to the CEO Agent (Build Spec §18): the one function
every inbound webhook route (src.api.routes.webhooks) calls after signature verification, replay
guard and rate limit have all passed.

Every message is answered by the CEO Agent through the LLM router (src.agents.llm_router), with
what it knows of the trading desk today (src.orchestrator.agents.desk_context) in front of it, and
a fixed reply when no provider answers. (Until December 2026 an instruction started an "organization
run" instead; those went with the older pipeline.) The reply goes back out through the same channel
the message came in on (src.notifications.senders).

**Deny-by-default on the sender allowlist.** A message from a sender_id not in the channel's
`allowed_sender_ids` is never routed anywhere: logged and dropped, not accepted as anonymous.
Signature verification proves the *channel* is genuine; this proves the *person* may use it.
"""

from dataclasses import dataclass

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.agents.llm_router import LlmRouter, LlmRouterExhaustedError, get_llm_router
from src.notifications.channel_store import NotificationChannelStore
from src.notifications.senders import SendResult, send_to_channel
from src.notifications.types import NotificationChannel

logger = structlog.get_logger(__name__)

_CEO_AGENT_ID = "ceo-agent"
_FALLBACK_QUERY_REPLY = (
    "TradingOS received your message, but no AI model answered. The day's trades, decisions and "
    "reports are on the Today and Trades screens; ask again once a model is set up in Settings."
)


@dataclass(frozen=True, slots=True)
class InboundRouteResult:
    accepted: bool
    reason: str | None
    classification: str | None
    run_id: str | None
    reply_text: str | None
    send_result: SendResult | None


async def route_inbound_message(
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis | None,
    channel_store: NotificationChannelStore,
    *,
    channel: NotificationChannel,
    sender_id: str,
    text: str,
    llm_router: LlmRouter | None = None,
) -> InboundRouteResult:
    config = channel_store.get_config(channel)
    if config is None or not config.enabled:
        logger.info("notifications.inbound_channel_not_configured", channel=channel.value)
        return InboundRouteResult(False, "channel not configured", None, None, None, None)

    if sender_id not in config.allowed_sender_ids:
        logger.warning(
            "notifications.inbound_sender_not_verified", channel=channel.value, sender_id=sender_id
        )
        return InboundRouteResult(False, "sender not in verified allowlist", None, None, None, None)

    from src.orchestrator.agents import desk_context

    try:
        async with session_factory() as db:
            context = await desk_context(db, about=text)
    except Exception:  # noqa: BLE001 - the answer goes without the desk, never not at all
        logger.warning("notifications.inbound_desk_context_failed", channel=channel.value)
        context = ""
    prompt = f"{context}\n\nThe operator asks: {text}" if context else text
    router = llm_router if llm_router is not None else get_llm_router()
    try:
        result = await router.complete(agent_id=_CEO_AGENT_ID, prompt=prompt)
        reply_text = result.text
    except LlmRouterExhaustedError:
        logger.warning("notifications.ceo_agent_reply_using_fallback", channel=channel.value)
        reply_text = _FALLBACK_QUERY_REPLY

    send_result = await send_to_channel(channel, config, reply_text)

    return InboundRouteResult(
        accepted=True,
        reason=None,
        classification="query",
        run_id=None,
        reply_text=reply_text,
        send_result=send_result,
    )
