"""E2E test-fixture seeding for the automatic kill switch (e2e/kill-switch-auto.spec.ts).

The monitor trips the switch when measured equity has fallen far enough below its highest recorded
value on the same capital base. Reaching that through the engine would need a real losing run, so
this writes the starting state directly:

- one closed paper trade of the playbooks, so the paper account holds their capital (the
  `orchestrator_capital` risk limit) and there is something to measure;
- a last mark for every open paper trade (at its entry), so none is unpriced (an unpriced trade
  makes the equity unknown, which is the right thing for the monitor to say and the wrong thing
  for this spec to wait on);
- one earlier reading with an equity of `--peak` (default 50,000,000) on that same capital base,
  taken just now: a reading from before the last human reset would be ignored, since a reset
  re-bases the peak.

Measured equity is then a tiny fraction of that peak, so the next evaluation trips the switch.

Usage:
    python scripts/seed_e2e_equity.py [--peak 50000000]
"""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from src.core.db import get_session_factory
from src.models.equity_snapshot import EquitySnapshot
from src.models.orchestrator_trade import OrchestratorTrade
from src.orchestration.risk_limit_catalog import limit_spec
from src.orchestration.risk_limits import get_effective_risk_limit


async def seed(peak: float) -> None:
    session_factory = get_session_factory()
    now = datetime.now(UTC)
    # The trade is dated long ago: it gives the paper account its capital without showing in any
    # period another spec reads (the Trades journal expects an empty week).
    then = now - timedelta(days=400)
    async with session_factory() as db:
        spec = limit_spec("orchestrator_capital")
        assert spec is not None
        capital = await get_effective_risk_limit(db, spec.name, spec.default)
        db.add(
            OrchestratorTrade(
                day=then.date(),
                mode="paper",
                playbook="orb",
                symbol="E2EEQUITY",
                side="buy",
                quantity=1,
                entry_at=then,
                entry_price=100.0,
                stop=99.0,
                target=102.0,
                flat_by="15:10",
                status="closed",
                net_pnl=0.0,
            )
        )
        open_trades = (
            (
                await db.execute(
                    select(OrchestratorTrade).where(
                        OrchestratorTrade.mode == "paper", OrchestratorTrade.status == "open"
                    )
                )
            )
            .scalars()
            .all()
        )
        for trade in open_trades:
            if trade.instrument == "equity" and trade.mark_price is None:
                trade.mark_price = trade.entry_price
            if trade.instrument != "equity" and trade.mark_value is None:
                trade.mark_value = trade.entry_value
        db.add(
            EquitySnapshot(
                mode="paper",
                taken_at=now,
                equity=peak,
                capital_base=capital,
                realized_net=0.0,
                unrealized=0.0,
                open_positions=0,
                unpriced_positions=0,
                price_source="real",
                peak_equity=peak,
                drawdown_pct=0.0,
                note="seeded by scripts/seed_e2e_equity.py",
            )
        )
        await db.commit()
    print(f"peak={peak}")
    print(f"capital={capital}")
    print(f"marked_trades={len(open_trades)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--peak", type=float, default=50_000_000.0)
    asyncio.run(seed(parser.parse_args().peak))
