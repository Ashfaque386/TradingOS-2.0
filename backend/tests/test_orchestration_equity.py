"""Equity measurement (Phase 3): capital + realized (net of costs) + unrealized, unknown -- never
zero -- whenever any part of it is unknown. The paper side is the playbooks' account; how it moves
with their trades is tested in tests/test_orchestrator_trading.py and test_orchestrator_fno.py.
"""

from datetime import UTC, datetime, timedelta

from src.models.equity_snapshot import EquitySnapshot
from src.orchestration.equity import (
    measure_equity,
    measure_paper_equity,
    peak_equity_since,
    record_snapshot,
)


async def test_no_capital_anywhere_is_unknown_not_a_zero_equity(db_session_factory, redis_client):
    async with db_session_factory() as db:
        sample = await measure_paper_equity(db, redis_client, price_source="none")

    assert sample.equity is None
    assert sample.capital_base == 0.0
    assert "the playbooks have no capital" in sample.note


def _trade(mode: str, *, status: str = "open", mark: float | None = None, net: float | None = None):
    from src.models.orchestrator_trade import OrchestratorTrade

    now = datetime.now(UTC)
    return OrchestratorTrade(
        day=now.date(),
        mode=mode,
        playbook="orb",
        symbol="EQTY",
        side="buy",
        quantity=10,
        entry_at=now,
        entry_price=100.0,
        stop=99.0,
        target=102.0,
        flat_by="15:10",
        status=status,
        costs=5.0,
        mark_price=mark,
        net_pnl=net,
    )


async def test_an_open_paper_trade_with_no_mark_makes_the_equity_unknown_not_zero(
    db_session_factory, redis_client
):
    async with db_session_factory() as db:
        db.add(_trade("paper"))
        await db.commit()
        sample = await measure_paper_equity(db, redis_client, price_source="none")

    assert sample.equity is None and sample.unrealized is None
    assert (sample.open_positions, sample.unpriced_positions) == (1, 1)
    assert "1 open position(s) have no price" in sample.note


async def test_an_open_paper_trade_is_priced_at_its_last_mark_less_its_costs(
    db_session_factory, redis_client
):
    async with db_session_factory() as db:
        db.add(_trade("paper", mark=110.0))
        db.add(_trade("paper", status="closed", net=250.0))
        await db.commit()
        sample = await measure_equity(db, redis_client, "paper")

    assert sample.realized_net == 250.0
    assert sample.unrealized == 95.0  # +10 a share on 10, less the 5 it cost to open
    assert sample.equity == sample.capital_base + 345.0


async def test_an_open_live_trade_is_priced_at_the_brokers_quote_or_not_at_all(
    db_session_factory, redis_client, monkeypatch
):
    from src.core.config import get_settings

    monkeypatch.setattr(get_settings(), "live_starting_capital", 250_000.0)
    async with db_session_factory() as db:
        db.add(_trade("live"))
        await db.commit()

        async def quote(_symbol):
            return 104.0

        async def no_quote(_symbol):
            return None

        priced = await measure_equity(db, redis_client, "live", live_quote=quote)
        unpriced = await measure_equity(db, redis_client, "live", live_quote=no_quote)

    assert priced.equity == 250_000.0 + 40.0 - 5.0
    assert unpriced.equity is None and unpriced.unpriced_positions == 1


async def test_live_without_a_starting_capital_is_unknown(db_session_factory, redis_client):
    async with db_session_factory() as db:
        sample = await measure_equity(db, redis_client, "live")

    assert sample.mode == "live"
    assert sample.equity is None
    assert "live starting capital is not set" in sample.note


async def test_live_with_a_starting_capital_is_measured_from_the_ledger(
    db_session_factory, redis_client, monkeypatch
):
    from src.core.config import get_settings

    monkeypatch.setattr(get_settings(), "live_starting_capital", 250_000.0)

    async def quote(_symbol):
        return None

    async with db_session_factory() as db:
        sample = await measure_equity(db, redis_client, "live", live_quote=quote)

    assert sample.equity == 250_000.0
    assert sample.capital_base == 250_000.0


async def test_the_peak_is_the_highest_measured_equity_since_the_cut_off(db_session_factory):
    base = datetime(2026, 10, 1, 5, 0, tzinfo=UTC)

    async with db_session_factory() as db:
        for minutes, equity in ((0, 100.0), (1, 150.0), (2, None), (3, 120.0)):
            db.add(
                EquitySnapshot(
                    mode="paper",
                    taken_at=base + timedelta(minutes=minutes),
                    equity=equity,
                    open_positions=0,
                    unpriced_positions=0,
                    price_source="real",
                )
            )
        db.add(
            EquitySnapshot(
                mode="live",
                taken_at=base,
                equity=9_999.0,
                open_positions=0,
                unpriced_positions=0,
                price_source="real",
            )
        )
        await db.commit()

        assert await peak_equity_since(db, "paper", None) == 150.0
        assert await peak_equity_since(db, "paper", base + timedelta(minutes=2)) == 120.0
        assert (
            await peak_equity_since(db, "paper", base + timedelta(minutes=1)) == 150.0
        )  # inclusive
        assert await peak_equity_since(db, "paper", base + timedelta(minutes=4)) is None
        assert await peak_equity_since(db, "live", None) == 9_999.0


async def test_the_peak_can_be_held_to_readings_on_one_capital_base(db_session_factory):
    base = datetime(2026, 10, 1, 5, 0, tzinfo=UTC)
    async with db_session_factory() as db:
        for minutes, equity, capital in ((0, 650.0, 600.0), (1, 520.0, 500.0)):
            db.add(
                EquitySnapshot(
                    mode="paper",
                    taken_at=base + timedelta(minutes=minutes),
                    equity=equity,
                    capital_base=capital,
                    open_positions=0,
                    unpriced_positions=0,
                    price_source="real",
                )
            )
        await db.commit()

        assert await peak_equity_since(db, "paper", None) == 650.0
        assert await peak_equity_since(db, "paper", None, capital_base=500.0) == 520.0
        assert await peak_equity_since(db, "paper", None, capital_base=400.0) is None


async def test_record_snapshot_keeps_the_reading_and_what_was_judged_from_it(db_session_factory):
    from src.orchestration.equity import EquitySample

    sample = EquitySample(
        mode="paper",
        equity=95.0,
        capital_base=100.0,
        realized_net=-3.0,
        unrealized=-2.0,
        open_positions=2,
        unpriced_positions=0,
        price_source="synthetic",
        note=None,
    )
    taken = datetime(2026, 10, 2, 6, 30, tzinfo=UTC)
    async with db_session_factory() as db:
        record_snapshot(db, sample, peak_equity=100.0, drawdown_pct=5.0, taken_at=taken)
        await db.commit()
        from sqlalchemy import select

        row = (await db.execute(select(EquitySnapshot))).scalar_one()

    assert (row.mode, row.equity, row.capital_base, row.realized_net, row.unrealized) == (
        "paper",
        95.0,
        100.0,
        -3.0,
        -2.0,
    )
    assert (row.open_positions, row.unpriced_positions, row.price_source) == (2, 0, "synthetic")
    assert (row.peak_equity, row.drawdown_pct, row.note) == (100.0, 5.0, None)
    assert row.taken_at == taken


def test_the_price_source_is_real_with_a_broker_synthetic_when_switched_on_else_none(monkeypatch):
    from src.core.config import get_settings
    from src.orchestration import equity as equity_module

    settings = get_settings()
    monkeypatch.setattr(equity_module, "is_broker_configured", lambda: True)
    assert equity_module.paper_price_source() == "real"

    monkeypatch.setattr(equity_module, "is_broker_configured", lambda: False)
    monkeypatch.setattr(settings, "paper_trading_synthetic", True)
    assert equity_module.paper_price_source() == "synthetic"

    monkeypatch.setattr(settings, "paper_trading_synthetic", False)
    assert equity_module.paper_price_source() == "none"


async def test_a_live_position_is_priced_at_the_brokers_quote_or_not_at_all():
    from types import SimpleNamespace

    from src.orchestration.equity import adapter_quote

    class _Broker:
        async def get_quote(self, symbol):
            if symbol == "BROKEN":
                raise ConnectionError("no quote")
            return SimpleNamespace(last_price=123.5)

    assert await adapter_quote(None)("TCS") is None  # no broker connected: no price
    assert await adapter_quote(_Broker())("TCS") == 123.5
    assert await adapter_quote(_Broker())("BROKEN") is None  # a failed quote is no price, not zero


async def test_the_configured_quote_follows_whichever_broker_is_connected_now(monkeypatch):
    from types import SimpleNamespace

    from src.orchestration import equity as equity_module

    class _Broker:
        async def get_quote(self, _symbol):
            return SimpleNamespace(last_price=77.0)

    monkeypatch.setattr(equity_module, "build_configured_adapter", lambda sandbox: _Broker())
    assert await equity_module.configured_live_quote()("INFY") == 77.0

    monkeypatch.setattr(equity_module, "build_configured_adapter", lambda sandbox: None)
    assert await equity_module.configured_live_quote()("INFY") is None
