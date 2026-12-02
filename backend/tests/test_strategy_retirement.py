"""Retiring a strategy (`Deprecated`): who may, what refuses it, what it records, and that a retired
strategy cannot be traded again. The status existed but nothing reached it (found on the live stack
on 2026-12-03, with two smoke-test strategies nobody could put away)."""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from src.core.roles import Role
from src.engine.paper_trading.depth import RealDepthOrderBookProvider
from src.engine.risk.compliance import ReferenceTableRegulatoryDataProvider
from src.models.audit_log import AuditLog
from src.models.live_trading_subscription import LiveTradingSubscription
from src.models.paper_trading_subscription import PaperTradingSubscription
from src.models.strategy import Strategy, StrategyStatus
from src.orchestration.paper_subscription_controls import (
    SubscriptionStateError,
    activate_subscription,
    deactivate_subscription,
)
from src.orchestration.paper_trading import enroll_in_paper_trading
from src.orchestration.strategies import create_strategy, create_version_with_validation
from src.orchestration.strategy_retirement import (
    DEPRECATED_ACTION,
    StrategyAlreadyDeprecatedError,
    StrategyDeprecatedError,
    StrategyNotFoundError,
    StrategyStillTradingError,
    deprecate_strategy,
)

_CODE = "def run_backtest(data, config):\n    return {}\n"


@pytest_asyncio.fixture
async def redis(redis_client):
    yield redis_client


async def _strategy(db_session_factory, status: StrategyStatus | None = None):
    async with db_session_factory() as db:
        strategy = await create_strategy(db, name=f"R-{uuid.uuid4().hex[:6]}", objective="o")
        version = await create_version_with_validation(db, strategy, _CODE)
        if status is not None:
            strategy.status = status.value
            await db.commit()
        return strategy.id, version.id


async def _status(db_session_factory, strategy_id) -> str:
    async with db_session_factory() as db:
        return (await db.get(Strategy, strategy_id)).status


async def _enroll(db_session_factory, version_id, symbol="INFY") -> PaperTradingSubscription:
    async with db_session_factory() as db:
        return await enroll_in_paper_trading(db, strategy_version_id=version_id, symbol=symbol)


async def _switch_off(db_session_factory, redis, subscription_id) -> None:
    async with db_session_factory() as db:
        await deactivate_subscription(
            db,
            redis,
            subscription_id,
            actor="tester",
            reason="pause",
            on_open_position=None,
            close_price=None,
            order_book_provider=RealDepthOrderBookProvider(redis),
            regulatory_provider=ReferenceTableRegulatoryDataProvider(),
        )


@pytest.mark.parametrize(
    "status", [s for s in StrategyStatus if s is not StrategyStatus.DEPRECATED]
)
async def test_any_status_but_deprecated_can_be_retired_with_a_reason_and_an_audit_row(
    db_session_factory, status
):
    strategy_id, _ = await _strategy(db_session_factory, status)

    async with db_session_factory() as db:
        retired = await deprecate_strategy(
            db, strategy_id, actor="ops@example.com", reason="  smoke-test residue  "
        )
    assert retired.status == StrategyStatus.DEPRECATED.value
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.DEPRECATED.value

    async with db_session_factory() as db:
        [row] = (
            await db.scalars(select(AuditLog).where(AuditLog.action == DEPRECATED_ACTION))
        ).all()
    assert (row.actor, row.entity_type, row.entity_id) == (
        "ops@example.com",
        "strategy",
        str(strategy_id),
    )
    assert row.details == {"from_status": status.value, "reason": "smoke-test residue"}


async def test_a_retired_strategy_cannot_be_retired_again_and_an_unknown_one_is_not_found(
    db_session_factory,
):
    strategy_id, _ = await _strategy(db_session_factory, StrategyStatus.CODING)
    async with db_session_factory() as db:
        await deprecate_strategy(db, strategy_id, actor="a", reason="done")
    async with db_session_factory() as db:
        with pytest.raises(StrategyAlreadyDeprecatedError):
            await deprecate_strategy(db, strategy_id, actor="a", reason="again")
        with pytest.raises(StrategyNotFoundError):
            await deprecate_strategy(db, uuid.uuid4(), actor="a", reason="who")


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
async def test_a_reason_is_required_and_bounded(db_session_factory, reason):
    strategy_id, _ = await _strategy(db_session_factory, StrategyStatus.CODING)
    async with db_session_factory() as db:
        with pytest.raises(ValueError):
            await deprecate_strategy(db, strategy_id, actor="a", reason=reason)
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.CODING.value


async def test_not_while_a_paper_subscription_is_on(db_session_factory, redis):
    strategy_id, version_id = await _strategy(db_session_factory, StrategyStatus.PAPER_TRADING)
    subscription = await _enroll(db_session_factory, version_id, "INFY")

    async with db_session_factory() as db:
        with pytest.raises(StrategyStillTradingError) as refused:
            await deprecate_strategy(db, strategy_id, actor="a", reason="retire")
    assert refused.value.paper_symbols == ["INFY"] and refused.value.live_symbols == []
    assert "paper trading on INFY" in str(refused.value)
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.PAPER_TRADING.value

    await _switch_off(db_session_factory, redis, subscription.id)
    async with db_session_factory() as db:
        await deprecate_strategy(db, strategy_id, actor="a", reason="retire")
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.DEPRECATED.value


async def test_not_while_a_live_subscription_is_on(db_session_factory):
    strategy_id, _ = await _strategy(db_session_factory, StrategyStatus.LIVE_ELIGIBLE)
    async with db_session_factory() as db:
        db.add(
            LiveTradingSubscription(
                strategy_id=strategy_id,
                symbol="TCS",
                broker_name="zerodha",
                is_active=True,
                max_intents_per_window=5,
                rate_limit_window_minutes=60,
                max_notional_per_intent=50_000.0,
                intent_expiry_seconds=90,
            )
        )
        await db.commit()

    async with db_session_factory() as db:
        with pytest.raises(StrategyStillTradingError) as refused:
            await deprecate_strategy(db, strategy_id, actor="a", reason="retire")
    assert refused.value.live_symbols == ["TCS"]
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.LIVE_ELIGIBLE.value


async def test_a_retired_strategy_cannot_be_enrolled_or_switched_back_on(db_session_factory, redis):
    strategy_id, version_id = await _strategy(db_session_factory, StrategyStatus.PAPER_TRADING)
    subscription = await _enroll(db_session_factory, version_id, "INFY")
    await _switch_off(db_session_factory, redis, subscription.id)
    async with db_session_factory() as db:
        await deprecate_strategy(db, strategy_id, actor="a", reason="retire")

    with pytest.raises(StrategyDeprecatedError):
        await _enroll(db_session_factory, version_id, "TCS")
    async with db_session_factory() as db:
        with pytest.raises(SubscriptionStateError, match="deprecated"):
            await activate_subscription(db, redis, subscription.id, actor="tester")
        assert (await db.get(PaperTradingSubscription, subscription.id)).is_active is False


# ---- the route ----


async def _login(client, make_user, role, email="ops@example.com") -> dict[str, str]:
    await make_user(email, "supersecret1", role)
    resp = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _path(strategy_id) -> str:
    return f"/api/v1/strategies/{strategy_id}/deprecate"


async def test_the_route_retires_it_and_says_why_it_will_not(client, make_user, db_session_factory):
    headers = await _login(client, make_user, Role.PORTFOLIO_MANAGER)
    strategy_id, version_id = await _strategy(db_session_factory, StrategyStatus.PAPER_TRADING)
    await _enroll(db_session_factory, version_id, "INFY")

    still_trading = await client.post(
        _path(strategy_id), json={"reason": "retire"}, headers=headers
    )
    assert still_trading.status_code == 409
    assert "INFY" in still_trading.json()["detail"]

    other_id, _ = await _strategy(db_session_factory, StrategyStatus.CODING)
    done = await client.post(_path(other_id), json={"reason": "smoke test"}, headers=headers)
    assert done.status_code == 200
    assert done.json()["status"] == "Deprecated"
    again = await client.post(_path(other_id), json={"reason": "smoke test"}, headers=headers)
    assert again.status_code == 409

    missing = await client.post(_path(uuid.uuid4()), json={"reason": "who"}, headers=headers)
    assert missing.status_code == 404
    short = await client.post(_path(other_id), json={"reason": "x"}, headers=headers)
    assert short.status_code == 422

    async with db_session_factory() as db:
        [row] = (
            await db.scalars(select(AuditLog).where(AuditLog.action == DEPRECATED_ACTION))
        ).all()
    assert row.actor == "ops@example.com"


async def test_an_auditor_cannot_retire_a_strategy(client, make_user, db_session_factory):
    headers = await _login(client, make_user, Role.READ_ONLY_AUDITOR, "auditor@example.com")
    strategy_id, _ = await _strategy(db_session_factory, StrategyStatus.CODING)
    response = await client.post(_path(strategy_id), json={"reason": "retire"}, headers=headers)
    assert response.status_code == 403
    assert await _status(db_session_factory, strategy_id) == StrategyStatus.CODING.value


async def test_enrolling_a_retired_strategy_over_http_is_a_conflict(
    client, make_user, db_session_factory, monkeypatch
):
    headers = await _login(client, make_user, Role.PORTFOLIO_MANAGER)
    strategy_id, version_id = await _strategy(db_session_factory, StrategyStatus.CODING)
    async with db_session_factory() as db:
        await deprecate_strategy(db, strategy_id, actor="a", reason="retire")

    import src.api.routes.paper_trading as paper_routes

    async def _listed(provider, symbol):
        return None  # no broker connected: the listing cannot be checked

    monkeypatch.setattr(paper_routes, "symbol_listing", _listed)
    response = await client.post(
        "/api/v1/paper-trading/subscriptions",
        json={"strategy_version_id": str(version_id), "symbol": "INFY"},
        headers=headers,
    )
    assert response.status_code == 409
    assert "deprecated" in response.json()["detail"]
