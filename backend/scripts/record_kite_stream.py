"""Records Zerodha's market-data stream for a few stocks, then reports what it showed (Screener
gaps plan, phase g6): how often each instrument ticked, whether the futures' full-mode ticks carry
open interest (open question O5), and how close the bars built from the ticks came to the
official minute candles. The logic is `src.data.kite_stream_recording`.

Run from backend/ (inside the backend container) with Zerodha connected in Settings, during market
hours (09:15 to 15:30 IST on a trading day):

    python -m scripts.record_kite_stream record rec.jsonl --minutes 30 INFY RELIANCE SBIN

and after the close (the official candles are published then):

    python -m scripts.record_kite_stream report rec.jsonl --official

`report` without `--official` reads the recording alone and needs no broker. With it, the
official candles are fetched once and kept beside the recording (`rec.official.json`), so the
pair can be replayed later with no broker at all. Neither file holds the API key or the access
token. Market data only: nothing here can place an order.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from src.brokers.base import BrokerCredentials
from src.brokers.zerodha import ZerodhaKiteAdapter
from src.data.kite_stream_recording import (
    compare,
    load_official,
    official_bars,
    official_path,
    read_recording,
    record,
    replay_bars,
    save_official,
    tick_report,
)
from src.security.secrets_store import get_secrets_store


def _zerodha() -> tuple[ZerodhaKiteAdapter, BrokerCredentials]:
    credentials: BrokerCredentials | None = get_secrets_store().get_credentials("zerodha")
    if credentials is None or not credentials.access_token:
        raise SystemExit("Zerodha is not connected: connect it in Settings > Brokers first.")
    if credentials.token_status != "valid":  # nosec B105: a status label, not a secret
        raise SystemExit("Zerodha's session has expired: reconnect it in Settings > Brokers.")
    return ZerodhaKiteAdapter(credentials), credentials


async def _record(out: Path, minutes: float, stocks: list[str]) -> None:
    adapter, credentials = _zerodha()
    result = await record(
        adapter,
        api_key=credentials.api_key,
        access_token=credentials.access_token or "",
        stocks=stocks,
        path=out,
        seconds=minutes * 60,
    )
    print(json.dumps(result, indent=2, sort_keys=True))


async def _report(path: Path, with_official: bool, out: Path | None) -> None:
    recording = read_recording(path)
    report = {"stream": tick_report(recording)}
    if with_official:
        kept = official_path(path)
        if kept.is_file():
            official = load_official(kept)
        else:
            adapter, _ = _zerodha()
            official = await official_bars(adapter, list(recording.stocks), recording.day)
            save_official(kept, official)
        report["bars"] = compare(replay_bars(recording), official)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if out is not None:
        out.write_text(text, encoding="utf-8")
    print(text, end="")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m scripts.record_kite_stream")
    commands = parser.add_subparsers(dest="command", required=True)
    rec = commands.add_parser("record", help="record the stream during market hours")
    rec.add_argument("out", type=Path)
    rec.add_argument("stocks", nargs="+")
    rec.add_argument("--minutes", type=float, default=30.0)
    rep = commands.add_parser("report", help="report on a recording")
    rep.add_argument("recording", type=Path)
    rep.add_argument("--official", action="store_true", help="compare with the official candles")
    rep.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.command == "record":
        asyncio.run(_record(args.out, args.minutes, [s.upper() for s in args.stocks]))
    else:
        asyncio.run(_report(args.recording, args.official, args.out))


if __name__ == "__main__":
    main(sys.argv[1:])
