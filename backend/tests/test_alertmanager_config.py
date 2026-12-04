"""The Alertmanager configuration the backend writes, and the test alert that proves the path.

An alert about the backend being down cannot go through the backend. So the rules for that carry
`delivery: direct`, and the configuration the backend renders sends those straight to the channels
that take `engine` alerts as well. With no such channel it is the repository's own file.
"""

import json
from pathlib import Path

import httpx
import pytest
import yaml
from cryptography.fernet import Fernet
from sqlalchemy import select

from src.api.routes.engine_alerts import TEST_ALERT_NAME, get_alertmanager_http_client
from src.core.config import get_settings
from src.core.roles import Role
from src.main import app
from src.models.audit_log import AuditLog
from src.notifications.alertmanager_config import (
    CONFIG_FILE_NAME,
    DIRECT_RECEIVER,
    DISCORD_URL_FILE,
    SLACK_URL_FILE,
    TELEGRAM_TOKEN_FILE,
    apply_alertmanager_config,
    render,
    write_config,
)
from src.notifications.channel_store import NotificationChannelConfig, NotificationChannelStore
from src.notifications.types import NotificationChannel

REPO = Path(__file__).resolve().parents[2]
RULES = yaml.safe_load(
    (REPO / "observability" / "prometheus" / "alert_rules.yml").read_text(encoding="utf-8")
)
COMPOSE = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
DISCORD_URL = "https://discord.com/api/webhooks/1/secret-discord"
SLACK_URL = "https://hooks.slack.com/services/T/B/secret-slack"
BOT_TOKEN = "123:secret-telegram"


def _engine(**fields) -> NotificationChannelConfig:
    return NotificationChannelConfig(alert_levels=["engine"], **fields)


def _all_channels() -> dict:
    return {
        NotificationChannel.DISCORD: _engine(webhook_url=DISCORD_URL),
        NotificationChannel.SLACK: _engine(webhook_url=SLACK_URL),
        NotificationChannel.TELEGRAM: _engine(bot_token=BOT_TOKEN, chat_id="-100123"),
    }


def test_with_no_channel_it_is_the_repository_file():
    repository = yaml.safe_load(
        (REPO / "observability" / "alertmanager" / "alertmanager.yml").read_text(encoding="utf-8")
    )

    rendered = render({}, token_file_name="webhook_token")

    assert rendered.document == repository
    assert rendered.secrets == {} and rendered.direct_channels == ()


def test_a_channel_taking_engine_alerts_hears_direct_alerts_without_its_secret_in_the_file():
    rendered = render(_all_channels(), token_file_name="webhook_token")

    assert rendered.direct_channels == ("discord", "slack", "telegram")
    assert rendered.document["route"]["routes"] == [
        {"matchers": ['delivery="direct"'], "receiver": DIRECT_RECEIVER}
    ]
    (direct,) = (r for r in rendered.document["receivers"] if r["name"] == DIRECT_RECEIVER)
    # The backend still records the episode when it is up.
    assert direct["webhook_configs"][0]["url"].endswith("/api/v1/webhooks/alertmanager")
    assert direct["discord_configs"][0]["webhook_url_file"].endswith(DISCORD_URL_FILE)
    assert direct["slack_configs"][0]["api_url_file"].endswith(SLACK_URL_FILE)
    assert direct["telegram_configs"][0]["chat_id"] == -100123
    assert rendered.secrets == {
        DISCORD_URL_FILE: DISCORD_URL,
        SLACK_URL_FILE: SLACK_URL,
        TELEGRAM_TOKEN_FILE: BOT_TOKEN,
    }
    text = json.dumps(rendered.document)
    assert "secret" not in text


@pytest.mark.parametrize(
    "config",
    [
        NotificationChannelConfig(webhook_url=DISCORD_URL, alert_levels=["kill-switch"]),
        NotificationChannelConfig(webhook_url=DISCORD_URL, alert_levels=["engine"], enabled=False),
        NotificationChannelConfig(alert_levels=["engine"]),  # no URL saved
    ],
    ids=["not-subscribed-to-engine", "switched-off", "no-url"],
)
def test_a_channel_that_does_not_take_engine_alerts_is_left_out(config):
    rendered = render({NotificationChannel.DISCORD: config}, token_file_name="webhook_token")

    assert rendered.direct_channels == ()
    assert "routes" not in rendered.document["route"]


def test_a_telegram_chat_named_by_handle_cannot_be_used_from_alertmanager():
    rendered = render(
        {NotificationChannel.TELEGRAM: _engine(bot_token=BOT_TOKEN, chat_id="@desk")},
        token_file_name="webhook_token",
    )

    assert rendered.direct_channels == ()
    assert rendered.secrets == {}


def test_writing_reports_a_change_once_and_removes_a_secret_no_longer_named(tmp_path):
    full = render(_all_channels(), token_file_name="webhook_token")

    assert write_config(full, tmp_path) is True
    assert write_config(full, tmp_path) is False  # nothing to reload
    assert (tmp_path / DISCORD_URL_FILE).read_text(encoding="utf-8") == DISCORD_URL
    assert yaml.safe_load((tmp_path / CONFIG_FILE_NAME).read_text(encoding="utf-8")) == (
        full.document
    )

    assert write_config(render({}, token_file_name="webhook_token"), tmp_path) is True
    assert not any((tmp_path / name).exists() for name in full.secrets)


def _store(tmp_path) -> NotificationChannelStore:
    return NotificationChannelStore(tmp_path / "channels.enc", Fernet.generate_key().decode())


async def test_alertmanager_is_asked_to_reload_only_when_the_file_changed(tmp_path):
    reloads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        reloads.append(f"{request.method} {request.url}")
        return httpx.Response(200)

    store = _store(tmp_path)
    store.set_config(NotificationChannel.SLACK, _engine(webhook_url=SLACK_URL))
    token = tmp_path / "token" / "webhook_token"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for _ in range(2):
            await apply_alertmanager_config(
                store, token_path=token, alertmanager_url="http://am:9093", client=client
            )

    assert reloads == ["POST http://am:9093/-/reload"]
    assert (token.parent / SLACK_URL_FILE).exists()


async def test_a_refused_reload_keeps_the_file_and_does_not_raise(tmp_path):
    store = _store(tmp_path)
    token = tmp_path / "token" / "webhook_token"
    transport = httpx.MockTransport(lambda r: httpx.Response(500, text="bad config"))
    async with httpx.AsyncClient(transport=transport) as client:
        rendered = await apply_alertmanager_config(
            store, token_path=token, alertmanager_url="http://am:9093", client=client
        )

    assert rendered is not None
    assert (token.parent / CONFIG_FILE_NAME).exists()


def test_the_backend_down_rules_go_straight_to_the_channels():
    rules = {r["alert"]: r for group in RULES["groups"] for r in group["rules"]}

    for name in ("MarketHoursBackendDown", "BackendDown"):
        assert rules[name]["labels"]["delivery"] == "direct", name
    assert rules["BackendDown"]["expr"].strip() == 'up{job="tradingos-backend"} == 0'


def test_alertmanager_starts_from_the_rendered_file_and_falls_back_to_the_repository_one():
    script = " ".join(COMPOSE["services"]["alertmanager"]["command"])

    assert "/etc/alertmanager/token/" + CONFIG_FILE_NAME in script
    assert "/etc/alertmanager/alertmanager.yml" in script
    assert "--storage.path=/alertmanager" in script
    # Compose interpolates a single $ itself (to nothing); the shell variable must be written $$.
    assert '"$$config"' in script
    assert '"$config"' not in script.replace("$$config", "")


# ---- the routes ----


async def _login(client, make_user, email="admin@example.com", role=Role.SYSTEM_ADMINISTRATOR):
    await make_user(email, "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def channels_on_disk(monkeypatch, tmp_path):
    """A channel store and token volume of the test's own, as the settings name them."""
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", key)
    monkeypatch.setenv("NOTIFICATION_CHANNEL_STORE_PATH", str(tmp_path / "channels.enc"))
    monkeypatch.setenv("ALERTMANAGER_TOKEN_PATH", str(tmp_path / "token" / "webhook_token"))
    monkeypatch.setenv("ALERTMANAGER_URL", "")
    get_settings.cache_clear()
    yield tmp_path
    app.dependency_overrides.pop(get_alertmanager_http_client, None)
    get_settings.cache_clear()


async def test_saving_a_channel_rewrites_the_configuration(client, make_user, channels_on_disk):
    headers = await _login(client, make_user)

    response = await client.post(
        "/api/v1/notification-channels/discord",
        json={"webhook_url": DISCORD_URL, "alert_levels": ["engine"]},
        headers=headers,
    )

    assert response.status_code == 204
    token_dir = channels_on_disk / "token"
    document = yaml.safe_load((token_dir / CONFIG_FILE_NAME).read_text(encoding="utf-8"))
    assert [r["name"] for r in document["receivers"]][-1] == DIRECT_RECEIVER
    assert (token_dir / DISCORD_URL_FILE).read_text(encoding="utf-8") == DISCORD_URL

    deleted = await client.delete("/api/v1/notification-channels/discord", headers=headers)
    assert deleted.status_code == 204
    assert not (token_dir / DISCORD_URL_FILE).exists()


def _capture(monkeypatch, status_code=200):
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(status_code)

    async def client_with_transport():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            yield client

    app.dependency_overrides[get_alertmanager_http_client] = client_with_transport
    monkeypatch.setenv("ALERTMANAGER_URL", "http://alertmanager:9093")
    get_settings.cache_clear()
    return sent


async def test_a_test_alert_is_sent_ends_by_itself_and_is_audited(
    client, make_user, db_session_factory, channels_on_disk, monkeypatch
):
    headers = await _login(client, make_user)
    sent = _capture(monkeypatch)

    response = await client.post("/api/v1/engine-alerts/alertmanager/test", headers=headers)

    assert response.status_code == 200
    (request,) = sent
    assert str(request.url) == "http://alertmanager:9093/api/v2/alerts"
    (alert,) = json.loads(request.content)
    assert alert["labels"] == {
        "alertname": TEST_ALERT_NAME,
        "severity": "info",
        "delivery": "direct",
    }
    assert alert["endsAt"] > alert["startsAt"]
    async with db_session_factory() as db:
        (entry,) = (
            await db.execute(
                select(AuditLog).where(AuditLog.action == "engine_alerts.test_alert_sent")
            )
        ).scalars()
    assert entry.actor == "admin@example.com"


async def test_a_test_alert_is_for_administrators_and_says_when_it_cannot_be_sent(
    client, make_user, channels_on_disk, monkeypatch
):
    pm = await _login(client, make_user, "pm@example.com", Role.PORTFOLIO_MANAGER)
    assert (
        await client.post("/api/v1/engine-alerts/alertmanager/test", headers=pm)
    ).status_code == 403

    admin = await _login(client, make_user)
    no_manager = await client.post("/api/v1/engine-alerts/alertmanager/test", headers=admin)
    assert no_manager.status_code == 503

    _capture(monkeypatch, status_code=400)
    refused = await client.post("/api/v1/engine-alerts/alertmanager/test", headers=admin)
    assert refused.status_code == 502
