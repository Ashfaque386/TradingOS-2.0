"""The single outbound-alert choke point (Build Spec §18): every one of
this phase's four alert levels (kill-switch trip, sign-off item, go-live
gate pass, daily summary -- src.notifications.types.AlertLevel, the exact
set the console's ALERT_LEVELS names) fans out through
`notify()`, never through a caller constructing its own httpx call. A
channel with no config, disabled, or not subscribed to this alert level
is silently skipped -- that is the normal, expected case for a fresh
install with nothing connected yet, not an error.

**Never raises.** A caller (the kill switch, the approvals module, the
live-trading pipeline) must never have its own transaction/flow broken by
a notification failure -- every per-channel send is wrapped, logged, and
folded into the returned result list rather than propagated. This is the
same "best-effort side channel" posture Phase 2's event bus already
established for its own Redis publish.

**A failure that may pass is sent again** (the channel could not be reached, was busy, or failed on
its own side): up to three times over about a minute and a half, in the background, so no caller
waits. A refusal (a wrong token) is not: it would only repeat. Alerts waiting to be sent again are
kept in memory, so a restart drops them.
"""

import asyncio
from typing import Any

import structlog

from src.notifications.channel_store import get_notification_channel_store
from src.notifications.senders import SendResult, describe_error, send_to_channel
from src.notifications.types import AlertLevel, NotificationChannel

logger = structlog.get_logger(__name__)

# How long after each failure the same message is tried again on that channel.
RESEND_AFTER_SECONDS = (5.0, 20.0, 60.0)
_resending: set[asyncio.Task[None]] = set()


async def _resend(channel: NotificationChannel, level: AlertLevel, text: str) -> None:
    for attempt, wait in enumerate(RESEND_AFTER_SECONDS, start=2):
        await asyncio.sleep(wait)
        try:
            config = get_notification_channel_store().get_config(channel)
            if config is None or not config.receives(level):
                return  # switched off, or no longer wanted, since the first try
            result = await send_to_channel(channel, config, text)
        except Exception as exc:  # noqa: BLE001 - nobody waits for this task to raise to
            result = SendResult(channel, False, None, describe_error(exc))
        if result.ok:
            logger.info(
                "notifications.alert_resent",
                channel=channel.value,
                alert_level=level.value,
                attempt=attempt,
            )
            return
        if not result.transient:
            break
    logger.warning(
        "notifications.alert_not_delivered",
        channel=channel.value,
        alert_level=level.value,
        error=result.error,
    )


async def drain_resends() -> None:
    """Waits for the alerts being sent again (tests)."""
    while _resending:
        await asyncio.gather(*list(_resending))


async def notify(
    level: AlertLevel, *, title: str, body: str, details: dict[str, Any] | None = None
) -> list[SendResult]:
    text = f"[{level.value.upper()}] {title}\n{body}"
    if details:
        text += "\n" + "\n".join(f"{k}: {v}" for k, v in details.items())

    try:
        store = get_notification_channel_store()
    except Exception:  # noqa: BLE001 - no encryption key configured yet is a valid, silent no-op
        logger.warning("notifications.store_unavailable", alert_level=level.value)
        return []

    channels = store.channels_subscribed_to(level)
    results: list[SendResult] = []
    for channel in channels:
        config = store.get_config(channel)
        if config is None:
            continue
        try:
            result = await send_to_channel(channel, config, text)
        except Exception as exc:  # noqa: BLE001 - one channel's failure must never block another
            logger.exception(
                "notifications.send_crashed", channel=channel.value, alert_level=level.value
            )
            result = SendResult(channel, False, None, describe_error(exc))
        results.append(result)
        # `alert_level`, not `level`: structlog's own `level` key (the log's severity) would
        # replace it.
        if result.ok:
            logger.info("notifications.alert_sent", channel=channel.value, alert_level=level.value)
        else:
            logger.warning(
                "notifications.alert_failed",
                channel=channel.value,
                alert_level=level.value,
                error=result.error,
            )
            if result.transient:
                task = asyncio.create_task(_resend(channel, level, text))
                _resending.add(task)
                task.add_done_callback(_resending.discard)

    return results
