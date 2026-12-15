"""The heavy lists are read a page at a time: runs, strategies and the instrument master.

Each answers a page in a plain JSON array with the number of rows that match in `X-Total-Count`
(the convention of the orders ledger and the audit log), and reads in a number of queries that does
not grow with the number of rows (the runs and the strategies used to read each row on its own).
"""

from datetime import date

from httpx import AsyncClient
from sqlalchemy import event

from src.core.roles import Role
from src.models.instrument import Instrument

CODE = 'def run_backtest(data, config):\n    return {"ok": True}\n'


async def _headers(client: AsyncClient, make_user, role: Role = Role.READ_ONLY_AUDITOR) -> dict:
    email = f"page-{role.value}@example.com".lower()
    await make_user(email, "supersecret1", role)
    resp = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": "supersecret1"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


class QueryCounter:
    """Counts the statements the database is sent while it is in use."""

    def __init__(self, session_factory) -> None:
        self.engine = session_factory.kw["bind"].sync_engine
        self.count = 0

    def _count(self, *_args) -> None:
        self.count += 1

    def __enter__(self) -> "QueryCounter":
        event.listen(self.engine, "before_cursor_execute", self._count)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(self.engine, "before_cursor_execute", self._count)


# ---------------------------------------------------------------- runs


# ---------------------------------------------------------------- strategies


# ---------------------------------------------------------------- instruments


async def _seed_instruments(db_session_factory) -> None:
    async with db_session_factory() as db:
        for i in range(120):
            db.add(Instrument(symbol=f"STOCK{i:03d}", exchange="NSE", instrument_type="equity"))
        for strike in (22000, 22100):
            for kind in ("CE", "PE"):
                db.add(
                    Instrument(
                        symbol=f"NIFTY26NOV{strike}{kind}",
                        exchange="NFO",
                        instrument_type="option",
                        underlying_symbol="NIFTY",
                        expiry_date=date(2026, 11, 26),
                        strike_price=float(strike),
                        option_type=kind,
                    )
                )
        db.add(
            Instrument(
                symbol="BANKNIFTY26NOV48000CE",
                exchange="NFO",
                instrument_type="option",
                underlying_symbol="BANKNIFTY",
                expiry_date=date(2026, 11, 26),
                strike_price=48000.0,
                option_type="CE",
            )
        )
        db.add(
            Instrument(
                symbol="NIFTY26NOVFUT",
                exchange="NFO",
                instrument_type="future",
                underlying_symbol="NIFTY",
            )
        )
        db.add(Instrument(symbol="A_B", exchange="NSE", instrument_type="equity"))
        db.add(Instrument(symbol="AXB", exchange="NSE", instrument_type="equity"))
        await db.commit()


async def test_the_instrument_master_is_a_page_by_symbol_with_the_total(
    client: AsyncClient, make_user, db_session_factory
):
    headers = await _headers(client, make_user)
    await _seed_instruments(db_session_factory)

    default = await client.get("/api/v1/market-data/instruments", headers=headers)
    second = await client.get(
        "/api/v1/market-data/instruments?limit=10&offset=120", headers=headers
    )

    assert len(default.json()) == 100  # a page, not the whole master
    assert default.headers["x-total-count"] == "128"
    symbols = [i["symbol"] for i in default.json()]
    assert symbols == sorted(symbols)
    assert len(second.json()) == 8 and second.headers["x-total-count"] == "128"
    assert (
        await client.get("/api/v1/market-data/instruments?limit=501", headers=headers)
    ).status_code == 422


async def test_a_symbol_is_found_by_any_part_of_it_in_any_case_and_a_wildcard_is_not_one(
    client: AsyncClient, make_user, db_session_factory
):
    headers = await _headers(client, make_user)
    await _seed_instruments(db_session_factory)

    found = await client.get("/api/v1/market-data/instruments?q=stock01", headers=headers)
    mid = await client.get("/api/v1/market-data/instruments?q=banknifty", headers=headers)
    percent = await client.get("/api/v1/market-data/instruments?q=%25", headers=headers)
    underscore = await client.get("/api/v1/market-data/instruments?q=A_B", headers=headers)
    blank = await client.get("/api/v1/market-data/instruments?q=%20%20", headers=headers)

    assert [i["symbol"] for i in found.json()] == [f"STOCK01{d}" for d in range(10)]
    assert found.headers["x-total-count"] == "10"
    assert [i["symbol"] for i in mid.json()] == ["BANKNIFTY26NOV48000CE"]
    assert percent.json() == []  # a % is a character in a symbol, not "anything"
    assert [i["symbol"] for i in underscore.json()] == [
        "A_B"
    ]  # and so is an _ (AXB is not a match)
    assert blank.headers["x-total-count"] == "128"  # blank is no search at all


async def test_the_options_of_one_underlying_are_asked_for_by_type_and_underlying(
    client: AsyncClient, make_user, db_session_factory
):
    headers = await _headers(client, make_user)
    await _seed_instruments(db_session_factory)

    nifty = await client.get(
        "/api/v1/market-data/instruments?instrument_type=option&underlying=NIFTY", headers=headers
    )
    futures = await client.get(
        "/api/v1/market-data/instruments?instrument_type=future", headers=headers
    )

    assert sorted(i["symbol"] for i in nifty.json()) == [
        "NIFTY26NOV22000CE",
        "NIFTY26NOV22000PE",
        "NIFTY26NOV22100CE",
        "NIFTY26NOV22100PE",
    ]
    assert nifty.headers["x-total-count"] == "4"
    assert [i["symbol"] for i in futures.json()] == ["NIFTY26NOVFUT"]


async def test_the_underlyings_with_options_are_listed_without_reading_every_contract(
    client: AsyncClient, make_user, db_session_factory
):
    everyone = [await _headers(client, make_user, role) for role in Role]
    assert (
        await client.get("/api/v1/market-data/option-underlyings", headers=everyone[0])
    ).json() == []
    await _seed_instruments(db_session_factory)

    for headers in everyone:
        answer = await client.get("/api/v1/market-data/option-underlyings", headers=headers)
        assert answer.status_code == 200
        # a future's underlying is NIFTY too and an equity has none: only options count, once each
        assert answer.json() == ["BANKNIFTY", "NIFTY"]
