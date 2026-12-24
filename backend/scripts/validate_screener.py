"""The Screener's validation harness (gap V1). It writes docs/screener/screener-validation.md.

Run from backend/ (inside the backend container, or a checkout with the backend's .venv):

    python -m scripts.validate_screener replay [--store DIR] [--out FILE] [--every 5] [--workers 4]
    python -m scripts.validate_screener download --sessions 60 [--store DIR]

`replay` reads the sessions the Screener kept (data_lake/screener by default) and writes the report.
It changes nothing and needs no broker. `download` needs a broker connected today (Settings >
Brokers) and the F&O universe loaded; it fetches past sessions read-only, through the broker's rate
limiter (about 15 calls a stock for 60 sessions: some 20 minutes at Kite's 3 a second), into its
own folder (data_lake/screener-validation by default), never the live one. Then run `replay
--store` on that folder. Nothing here places an order or changes a limit.
"""

import argparse
import asyncio
import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from src.engine.screener.bar_builder import IST
from src.orchestration.screener_minute import ScreenerStore, default_store
from src.orchestration.screener_validation import (
    DEFAULT_EVERY,
    DEFAULT_SEED,
    RECOMMENDED_SESSIONS,
    download_sessions,
    load_histories,
    render_report,
    replay,
    summary_lines,
    write_report,
)

DOCS = Path(__file__).resolve().parents[2] / "docs"
DEFAULT_REPORT = DOCS / "screener" / "screener-validation.md"


def validation_store() -> ScreenerStore:
    return ScreenerStore(default_store().root.parent / "screener-validation")


def run_replay(args: argparse.Namespace) -> int:
    store = ScreenerStore(Path(args.store)) if args.store else default_store()
    sessions, histories = load_histories(store, since=args.since, until=args.until)
    print(f"{len(sessions)} sessions, {len(histories)} stocks in {store.root}", flush=True)
    result = replay(histories, every=args.every, seed=args.seed, workers=args.workers)
    text = render_report(
        sessions,
        result,
        store=str(store.root),
        every=args.every,
        seed=args.seed,
        generated_at=datetime.now(UTC),
    )
    write_report(Path(args.out), text)
    if sessions:
        for line in summary_lines(result):
            print(line)
    print(f"Wrote {args.out}")
    return 0


async def _download(args: argparse.Namespace) -> int:
    from src.brokers.factory import build_configured_adapter
    from src.core.db import AsyncSessionLocal
    from src.orchestration.screener_minute import MinuteScreener, broker_readiness

    ready = broker_readiness()
    if ready.state != "ready":
        print(ready.detail, file=sys.stderr)
        return 1
    reader = build_configured_adapter()
    if reader is None:
        print("No broker connected (Settings > Brokers).", file=sys.stderr)
        return 1
    store = ScreenerStore(Path(args.store)) if args.store else validation_store()
    today = datetime.now(UTC).astimezone(IST).date()
    async with AsyncSessionLocal() as db:
        members = await MinuteScreener(store).load_universe(db, reader, today)
    if not members:
        print("The F&O universe is not loaded (Settings > F&O universe).", file=sys.stderr)
        return 1
    print(f"Downloading {args.sessions} sessions for {len(members)} stocks into {store.root}")
    summary = await download_sessions(reader, members, store, today, args.sessions)
    print(f"{summary.sessions_written} sessions written, {summary.daily_files} daily files.")
    print(f"Next: python -m scripts.validate_screener replay --store {store.root}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m scripts.validate_screener", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("replay", help="replay kept sessions and write the report")
    r.add_argument("--store", help="a screener store folder (default: the live one)")
    r.add_argument("--out", default=str(DEFAULT_REPORT), help="the report (default: %(default)s)")
    r.add_argument("--every", type=int, default=DEFAULT_EVERY, help="score every N minutes")
    r.add_argument("--seed", type=int, default=DEFAULT_SEED, help="seeds the event baselines")
    r.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    r.add_argument("--since", type=date.fromisoformat, help="first session (YYYY-MM-DD)")
    r.add_argument("--until", type=date.fromisoformat, help="last session (YYYY-MM-DD)")
    d = sub.add_parser("download", help="fetch past sessions from the connected broker")
    d.add_argument("--sessions", type=int, default=RECOMMENDED_SESSIONS)
    d.add_argument("--store", help="where to (default: data_lake/screener-validation)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "replay":
        return run_replay(args)
    return asyncio.run(_download(args))


if __name__ == "__main__":
    raise SystemExit(main())
