"""The indices' past minute bars (NIFTY, BANKNIFTY), for the orchestrator's index playbooks.

The minute Screener keeps the indices' bars from the day it first runs with Phase 4, and backfills
its own last 21 sessions. This fetches the same for a store's older days, by default the Screener
validation download (`<data lake>/screener-validation`), so its recorded days can be replayed with
the indices too. Read-only at the broker: one minute-history call per index per five days, through
the adapter's rate limiter. A day the store already has an index file for is never fetched again.

    python -m scripts.backfill_index_bars              # the validation download's days
    python -m scripts.backfill_index_bars --store PATH --sessions 60
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

from src.engine.screener.bar_builder import IST


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m scripts.backfill_index_bars", description=__doc__)
    p.add_argument("--store", help="a screener store folder (default: the validation download)")
    p.add_argument("--sessions", type=int, default=60, help="trading days back (default: 60)")
    return p


async def _run(args: argparse.Namespace) -> int:
    from src.brokers.factory import build_configured_adapter
    from src.orchestration.screener_minute import (
        MinuteScreener,
        ScreenerStore,
        broker_readiness,
        default_store,
    )

    ready = broker_readiness()
    if ready.state != "ready":
        print(ready.detail, file=sys.stderr)
        return 1
    reader = build_configured_adapter()
    if reader is None:
        print("No broker connected (Settings > Brokers).", file=sys.stderr)
        return 1
    validation = default_store().root.parent / "screener-validation"
    store = ScreenerStore(Path(args.store) if args.store else validation)
    today = datetime.now(UTC).astimezone(IST).date()
    written = await MinuteScreener(store).backfill_indices(
        reader, today, sessions=args.sessions, lookback_days=args.sessions * 2 + 14
    )
    print(f"{written} index session file(s) written into {store.root / 'index_sessions'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_run(parser().parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
