"""Real option legs for an options strategy (src.orchestration.option_legs; phase g11 for a strategy
made by hand): a bear call credit spread on NIFTY at the broker's price, priced from the broker's
chain, or no legs at all with the reason. The contracts and prices here are test data in the
broker's own types; the fake reader has no order method.
"""

from datetime import UTC, date, datetime, timedelta

from httpx import AsyncClient

from src.api.routes.strategies import OPTIONS_UNDERLYING, get_strategy_broker_adapter
from src.brokers.base import BrokerQuote, OptionChainEntry, OptionContract, option_symbol
from src.core.roles import Role
from src.main import app
from src.orchestration.option_legs import (
    NO_BROKER,
    bear_call_spread,
    bear_call_spread_at_market,
)

DAY = date.today()
# Far enough out for the paper planner's minimum days to expiry, whenever the suite runs.
EXPIRY = DAY + timedelta(days=15)
STRIKES = [24000.0, 24100.0, 24200.0, 24300.0, 24400.0, 24500.0]
CALLS = {
    24000.0: 260.0,
    24100.0: 190.5,
    24200.0: 131.0,
    24300.0: 84.25,
    24400.0: 50.0,
    24500.0: 27.5,
}


class FakeNifty:
    def __init__(
        self, spot: float | Exception = 24_210.0, calls: dict[float, float | None] = CALLS
    ):
        self.spot = spot
        self.calls = calls

    async def get_quote(self, symbol: str) -> BrokerQuote:
        if isinstance(self.spot, Exception):
            raise self.spot
        return BrokerQuote(symbol, self.spot, None, None, datetime(2026, 12, 14, 9, 30, tzinfo=UTC))

    async def get_option_contracts(self, underlying: str) -> list[OptionContract]:
        return [
            OptionContract(
                option_symbol(underlying, EXPIRY, strike, kind),
                underlying,
                EXPIRY,
                strike,
                kind,
                75,
                0.05,
            )
            for strike in STRIKES
            for kind in ("CE", "PE")
        ]

    async def get_option_chain(self, underlying: str, expiry: str) -> list[OptionChainEntry]:
        return [
            OptionChainEntry(strike, f"C{strike:g}", None, price, None)
            for strike, price in self.calls.items()
        ]


async def test_at_market_the_spread_sells_the_call_nearest_the_index_and_buys_two_strikes_up():
    outcome = await bear_call_spread_at_market(FakeNifty(), "NIFTY", DAY)

    assert outcome.reason is None
    plan = outcome.plan
    assert (plan.underlying, plan.expiry) == ("NIFTY", EXPIRY.isoformat())
    assert plan.legs == [
        {"option_type": "CE", "strike": 24400.0, "action": "buy", "qty": 75},
        {"option_type": "CE", "strike": 24200.0, "action": "sell", "qty": 75},
    ]
    assert plan.chain["strikes"][24200.0] == {"ce_ltp": 131.0, "pe_ltp": None}
    assert plan.source == f"the broker's option chain, read on {DAY.isoformat()}"


async def test_without_a_broker_or_a_price_there_are_no_legs_and_the_reason_says_why():
    assert (await bear_call_spread_at_market(None, "NIFTY", DAY)).reason == NO_BROKER
    failed = await bear_call_spread_at_market(
        FakeNifty(spot=RuntimeError("token expired")), "NIFTY", DAY
    )
    assert (failed.plan, failed.reason) == (
        None,
        "the price of NIFTY could not be read: token expired",
    )
    for spot in (None, 0.0):
        outcome = await bear_call_spread(FakeNifty(), "NIFTY", spot, DAY)
        assert (outcome.plan, outcome.reason) == (
            None,
            "there is no price to find the at-the-money strike by",
        )
    unpriced = await bear_call_spread_at_market(
        FakeNifty(calls={**CALLS, 24400.0: None}), "NIFTY", DAY
    )
    assert unpriced.reason == "the broker's chain quotes no price for CE 24400"


async def _login(client: AsyncClient, email: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return resp.json()["access_token"]


async def _create_options_strategy(client: AsyncClient, make_user, adapter) -> dict:
    await make_user("ops@example.com", "supersecret1", Role.SYSTEM_ADMINISTRATOR)
    token = await _login(client, "ops@example.com", "supersecret1")
    app.dependency_overrides[get_strategy_broker_adapter] = lambda: adapter
    try:
        resp = await client.post(
            "/api/v1/strategies",
            json={
                "name": "Spread",
                "objective": "A bear call spread",
                "instrument_class": "options",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
    finally:
        app.dependency_overrides.pop(get_strategy_broker_adapter, None)
    assert resp.status_code == 201
    return resp.json()["versions"][0]


async def test_an_options_strategy_made_in_the_console_gets_real_nifty_legs(client, make_user):
    version = await _create_options_strategy(client, make_user, FakeNifty())

    legs = version["options_legs"]
    assert OPTIONS_UNDERLYING == "NIFTY"
    assert (legs["underlying"], legs["expiry"]) == ("NIFTY", EXPIRY.isoformat())
    assert legs["chain_source"].startswith("the broker's option chain, read on ")
    assert [(leg["strike"], leg["action"], leg["ltp"]) for leg in legs["legs"]] == [
        (24400.0, "buy", 50.0),
        (24200.0, "sell", 131.0),
    ]
    assert legs["naked_scan_blocked"] is False
    assert version["sandbox_passed"] is True


async def test_without_a_broker_it_gets_no_legs_and_is_blocked_with_the_reason(client, make_user):
    version = await _create_options_strategy(client, make_user, None)

    legs = version["options_legs"]
    assert legs["legs"] == []
    assert legs["naked_scan_blocked"] is True
    assert legs["naked_scan_reasons"] == [f"no option legs: {NO_BROKER}"]
    assert version["sandbox_passed"] is False
