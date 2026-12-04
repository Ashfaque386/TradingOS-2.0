"""Gap G17, made by the app: Upstox's quote recordings and the two brokers' closes compared.

No broker is called: the recorder and the comparison take adapters, and the tests hand in their own.
"""

import json
from datetime import UTC, date, datetime, timedelta

import pytest

from src.api.routes.broker_checks import get_comparison_adapters
from src.brokers.base import BrokerCredentials, Candle
from src.core.config import get_settings
from src.core.roles import Role
from src.data.broker_comparison import compare_closes
from src.data.broker_recordings import (
    RECORDINGS_DIR,
    list_recordings,
    record_if_needed,
    still_needed,
)
from src.engine.paper_trading.market_hours import IST
from src.main import app

# Thursday 3 December 2026, a trading day: 10:30 IST (open) and 15:50 IST (closed).
OPEN = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
CLOSED = datetime(2026, 12, 3, 10, 20, tzinfo=UTC)
SUNDAY = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)


def test_a_constant_ratio_has_no_step_and_a_changed_adjustment_has_one():
    days = [date(2026, 11, d) for d in range(2, 12)]
    upstox = {d: 100.0 for d in days}
    # Zerodha 2% lower until the 7th (adjusted for something Upstox has not), equal after.
    zerodha = {d: (98.0 if d < date(2026, 11, 7) else 100.0) for d in days}

    result = compare_closes(zerodha, upstox)

    assert result.days_compared == 10
    assert result.days_differing == 5
    assert result.max_difference_pct == 2.0
    assert [(s.day, s.ratio_before, s.ratio_after) for s in result.steps] == [
        (date(2026, 11, 7), 0.98, 1.0)
    ]
    assert result.largest[0].difference_pct == -2.0


def test_days_only_one_broker_has_are_counted_not_compared():
    result = compare_closes(
        {date(2026, 11, 2): 1.0, date(2026, 11, 3): 1.0}, {date(2026, 11, 3): 1.0}
    )

    assert (result.days_compared, result.only_first, result.only_second) == (1, 1, 0)
    assert result.steps == [] and result.days_differing == 0


class _FakeUpstox:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def raw_quote(self, symbol: str):
        self.asked.append(symbol)
        return f"NSE_EQ|{symbol}", {"status": "success", "data": {"last_price": 1.0}}


def _connected() -> BrokerCredentials:
    return BrokerCredentials(api_key="k", access_token="secret-token-0042")


async def test_one_recording_of_each_kind_and_then_none(tmp_path):
    fake = _FakeUpstox()

    first = await record_if_needed(tmp_path, _connected(), now=OPEN, adapter=fake)
    again = await record_if_needed(
        tmp_path, _connected(), now=OPEN + timedelta(minutes=5), adapter=fake
    )
    closed = await record_if_needed(tmp_path, _connected(), now=CLOSED, adapter=fake)

    assert first is not None and first.name.startswith("upstox-open-")
    assert again is None
    assert closed is not None and closed.name.startswith("upstox-closed-")
    assert still_needed(tmp_path) == set()
    body = json.loads(first.read_text(encoding="utf-8"))
    assert body["nse_session_open"] is True and set(body["quotes"]) == {"INFY", "RELIANCE"}
    assert "secret-token-0042" not in first.read_text(encoding="utf-8")  # no token in it
    assert [r.session for r in list_recordings(tmp_path)] == ["closed", "open"]


@pytest.mark.parametrize(
    ("moment", "credentials"),
    [
        (SUNDAY, BrokerCredentials(api_key="k", access_token="t")),
        (OPEN, None),
        (
            OPEN,
            BrokerCredentials(
                api_key="k", access_token="t", token_expires_at="2026-12-01T00:00:00+00:00"
            ),
        ),
        (OPEN, BrokerCredentials(api_key="k")),
    ],
    ids=["not-a-trading-day", "not-connected", "token-expired", "never-signed-in"],
)
async def test_nothing_is_recorded_when_it_cannot_be(tmp_path, moment, credentials):
    fake = _FakeUpstox()

    assert await record_if_needed(tmp_path, credentials, now=moment, adapter=fake) is None
    assert fake.asked == [] and list_recordings(tmp_path) == []


# ---- the routes ----


async def _login(client, make_user, role=Role.PORTFOLIO_MANAGER):
    await make_user("someone@example.com", "supersecret1", role)
    response = await client.post(
        "/api/v1/auth/login", json={"email": "someone@example.com", "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_recordings_are_listed_and_handed_over_and_nothing_else_is(
    client, make_user, monkeypatch, tmp_path
):
    monkeypatch.setattr(get_settings(), "postgres_backup_path", str(tmp_path))
    written = await record_if_needed(
        tmp_path / RECORDINGS_DIR, _connected(), now=OPEN, adapter=_FakeUpstox()
    )
    (tmp_path / "secret.json").write_text("{}", encoding="utf-8")
    headers = await _login(client, make_user)

    listing = (await client.get("/api/v1/market-data/broker-recordings", headers=headers)).json()
    one = await client.get(f"/api/v1/market-data/broker-recordings/{written.name}", headers=headers)
    escape = await client.get(
        "/api/v1/market-data/broker-recordings/..%2Fsecret.json", headers=headers
    )

    assert [r["session"] for r in listing["recordings"]] == ["open"]
    assert listing["still_needed"] == ["closed"]
    assert one.status_code == 200 and one.json()["broker"] == "upstox"
    assert escape.status_code == 404


class _History:
    def __init__(self, closes: dict[date, float]) -> None:
        self.closes = closes

    async def get_historical_candles(self, symbol, interval, start, end):
        return [
            Candle(datetime(d.year, d.month, d.day, tzinfo=IST), c, c, c, c, 1)
            for d, c in sorted(self.closes.items())
            if start <= d <= end
        ]


async def test_the_comparison_needs_both_brokers_and_finds_the_step(client, make_user):
    headers = await _login(client, make_user)
    yesterday = datetime.now(IST).date() - timedelta(days=1)
    days = [yesterday - timedelta(days=n) for n in range(5, -1, -1)]
    step = days[3]
    zerodha = _History({d: (98.0 if d < step else 100.0) for d in days})
    upstox = _History({d: 100.0 for d in days})

    app.dependency_overrides[get_comparison_adapters] = lambda: {"zerodha": zerodha}
    try:
        refused = await client.get(
            "/api/v1/market-data/broker-comparison?symbol=INFY", headers=headers
        )
        app.dependency_overrides[get_comparison_adapters] = lambda: {
            "zerodha": zerodha,
            "upstox": upstox,
        }
        compared = await client.get(
            "/api/v1/market-data/broker-comparison?symbol=INFY&days=30", headers=headers
        )
    finally:
        app.dependency_overrides.pop(get_comparison_adapters, None)

    assert refused.status_code == 409 and "upstox" in refused.json()["detail"]
    body = compared.json()
    assert compared.status_code == 200
    assert body["days_compared"] == 6 and body["days_differing"] == 3
    assert body["steps"] == [{"day": step.isoformat(), "ratio_before": 0.98, "ratio_after": 1.0}]
