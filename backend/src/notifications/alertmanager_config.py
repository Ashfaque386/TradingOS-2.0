"""The Alertmanager configuration, written by the backend so that an alert about the backend itself
still reaches a person.

Every alert goes to the backend's webhook (`POST /api/v1/webhooks/alertmanager`), which records an
engine-alert episode and tells the channels subscribed to `engine`. That path needs the backend: an
alert saying the backend is down reaches nobody through it. So the rules for that (labelled
`delivery: direct`, observability/prometheus/alert_rules.yml) go to a receiver that also posts to
the channels straight from Alertmanager -- Discord's and Slack's incoming webhooks, Telegram's bot
API -- using the channels configured in Settings > Notification channels.

The backend renders this file into the volume Alertmanager already reads the webhook token from
(src.notifications.alertmanager_token), whenever it starts and whenever a channel is saved or
removed, and asks Alertmanager to reload. The webhook URLs and the bot token are not in the YAML:
each sits in a file of its own beside it, named by `*_file`, the same way the token is. Until the
backend has written the file, Alertmanager starts from observability/alertmanager/alertmanager.yml,
which is what this renders with no channel configured.

The document is written as JSON, which is YAML; no YAML writer is needed.
"""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import structlog

from src.notifications.channel_store import NotificationChannelConfig, NotificationChannelStore
from src.notifications.types import AlertLevel, NotificationChannel

logger = structlog.get_logger(__name__)

CONFIG_FILE_NAME = "alertmanager.yml"
# Where Alertmanager sees the backend's token volume (docker-compose.yml).
ALERTMANAGER_TOKEN_DIR = "/etc/alertmanager/token"  # nosec B105: a directory, not a credential
BACKEND_WEBHOOK_URL = "http://backend:8000/api/v1/webhooks/alertmanager"
BACKEND_RECEIVER = "tradingos-backend"
DIRECT_RECEIVER = "tradingos-direct"
DIRECT_MATCHER = 'delivery="direct"'
# The alert Settings sends to prove the path end to end (POST /engine-alerts/alertmanager/test).
TEST_ALERT_NAME = "TradingOSTestAlert"

DISCORD_URL_FILE = "discord_webhook_url"
SLACK_URL_FILE = "slack_webhook_url"
TELEGRAM_TOKEN_FILE = "telegram_bot_token"  # nosec B105: a file name, not the token
SECRET_FILES = (DISCORD_URL_FILE, SLACK_URL_FILE, TELEGRAM_TOKEN_FILE)


@dataclass(frozen=True)
class RenderedConfig:
    document: dict[str, Any]
    # file name -> content, for each secret the document names by `*_file`
    secrets: dict[str, str] = field(default_factory=dict)
    # the channels that receive direct alerts, for the log and Settings
    direct_channels: tuple[str, ...] = ()


def _backend_webhook(token_file_name: str) -> dict[str, Any]:
    return {
        "url": BACKEND_WEBHOOK_URL,
        "send_resolved": True,
        "http_config": {
            "authorization": {
                "type": "Bearer",
                "credentials_file": f"{ALERTMANAGER_TOKEN_DIR}/{token_file_name}",
            }
        },
    }


def _sends_engine_alerts(config: NotificationChannelConfig | None) -> bool:
    return config is not None and config.receives(AlertLevel.ENGINE)


def render(
    channels: dict[NotificationChannel, NotificationChannelConfig | None],
    *,
    token_file_name: str,
) -> RenderedConfig:
    """The configuration for these channels. With none that can receive direct alerts it is the
    repository's own alertmanager.yml: everything to the backend."""
    backend = {"name": BACKEND_RECEIVER, "webhook_configs": [_backend_webhook(token_file_name)]}
    route: dict[str, Any] = {
        "receiver": BACKEND_RECEIVER,
        "group_by": ["alertname"],
        "group_wait": "10s",
        "group_interval": "1m",
        "repeat_interval": "4h",
    }
    document: dict[str, Any] = {
        "global": {"resolve_timeout": "5m"},
        "route": route,
        "receivers": [backend],
    }

    direct: dict[str, Any] = {
        "name": DIRECT_RECEIVER,
        # The backend still hears about a direct alert when it is up (to record the episode).
        "webhook_configs": [_backend_webhook(token_file_name)],
    }
    secrets: dict[str, str] = {}
    names: list[str] = []

    discord = channels.get(NotificationChannel.DISCORD)
    if _sends_engine_alerts(discord) and discord is not None and discord.webhook_url:
        direct["discord_configs"] = [
            {
                "webhook_url_file": f"{ALERTMANAGER_TOKEN_DIR}/{DISCORD_URL_FILE}",
                "send_resolved": True,
            }
        ]
        secrets[DISCORD_URL_FILE] = discord.webhook_url
        names.append(NotificationChannel.DISCORD.value)

    slack = channels.get(NotificationChannel.SLACK)
    if _sends_engine_alerts(slack) and slack is not None and slack.webhook_url:
        direct["slack_configs"] = [
            {"api_url_file": f"{ALERTMANAGER_TOKEN_DIR}/{SLACK_URL_FILE}", "send_resolved": True}
        ]
        secrets[SLACK_URL_FILE] = slack.webhook_url
        names.append(NotificationChannel.SLACK.value)

    telegram = channels.get(NotificationChannel.TELEGRAM)
    if _sends_engine_alerts(telegram) and telegram is not None and telegram.bot_token:
        chat_id = (telegram.chat_id or "").strip()
        # Alertmanager takes a numeric chat id only; a channel @name cannot be used from here.
        if chat_id.lstrip("-").isdigit():
            direct["telegram_configs"] = [
                {
                    "bot_token_file": f"{ALERTMANAGER_TOKEN_DIR}/{TELEGRAM_TOKEN_FILE}",
                    "chat_id": int(chat_id),
                    "send_resolved": True,
                }
            ]
            secrets[TELEGRAM_TOKEN_FILE] = telegram.bot_token
            names.append(NotificationChannel.TELEGRAM.value)
        else:
            logger.warning("alertmanager_config.telegram_chat_id_not_numeric")

    if names:
        route["routes"] = [{"matchers": [DIRECT_MATCHER], "receiver": DIRECT_RECEIVER}]
        document["receivers"].append(direct)
    return RenderedConfig(document=document, secrets=secrets, direct_channels=tuple(names))


def _write(path: Path, text: str) -> None:
    # A temporary name and a rename: Alertmanager never reads half a file. World-readable inside a
    # volume shared only with Alertmanager, which runs as another user (see alertmanager_token).
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(text, encoding="utf-8")
    os.chmod(scratch, 0o644)
    os.replace(scratch, path)


def write_config(rendered: RenderedConfig, directory: Path) -> bool:
    """Writes the secrets, then the document; removes the secret files no longer named. True when
    anything changed, which is when Alertmanager needs to reload."""
    directory.mkdir(parents=True, exist_ok=True)
    changed = False
    for name in SECRET_FILES:
        path = directory / name
        if name in rendered.secrets:
            if not path.exists() or path.read_text(encoding="utf-8") != rendered.secrets[name]:
                _write(path, rendered.secrets[name])
                changed = True
        elif path.exists():
            path.unlink()
            changed = True
    text = json.dumps(rendered.document, indent=2, sort_keys=True) + "\n"
    target = directory / CONFIG_FILE_NAME
    if not target.exists() or target.read_text(encoding="utf-8") != text:
        _write(target, text)
        changed = True
    return changed


async def reload_alertmanager(base_url: str, client: httpx.AsyncClient | None = None) -> bool:
    """Asks Alertmanager to read its configuration again. Best effort: False (logged) when it
    cannot be reached or refuses the file, in which case it keeps the configuration it had."""
    if not base_url:
        return False
    url = f"{base_url.rstrip('/')}/-/reload"
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=5.0) as own:
                response = await own.post(url)
        else:
            response = await client.post(url)
    except httpx.HTTPError as exc:
        logger.warning("alertmanager_config.reload_unreachable", error=type(exc).__name__)
        return False
    if response.status_code != 200:
        logger.warning(
            "alertmanager_config.reload_refused",
            status=response.status_code,
            body=response.text[:300],
        )
        return False
    return True


async def apply_alertmanager_config(
    store: NotificationChannelStore,
    *,
    token_path: str | Path,
    alertmanager_url: str,
    client: httpx.AsyncClient | None = None,
) -> RenderedConfig | None:
    """Renders the configuration for the channels as stored now, writes it beside the token and,
    when it changed, asks Alertmanager to reload. Never raises: an alert path that cannot be
    updated keeps the one it had, and the log says so."""
    if not str(token_path):
        return None
    token = Path(token_path)
    try:
        channels = {channel: store.get_config(channel) for channel in NotificationChannel}
        rendered = render(channels, token_file_name=token.name)
        changed = write_config(rendered, token.parent)
    except Exception:  # noqa: BLE001 - the previous configuration stays in force
        logger.exception("alertmanager_config.not_written")
        return None
    if changed:
        reloaded = await reload_alertmanager(alertmanager_url, client)
        logger.info(
            "alertmanager_config.written",
            direct_channels=list(rendered.direct_channels),
            reloaded=reloaded,
        )
    return rendered
