"""What the refused setups would have made: the answer to "why was nothing traded today?" in rupees.

Every setup the desk weighed and did not take is followed on the day's recorded one-minute prices,
from the minute it was seen, with the stop and the target its own exit plan had, under the rules a
real paper trade is watched by (`trading.bar_exit`): the stop first when one minute touches both,
out at the flat-by time. It is sized by the app's own limits as if it were the only trade, and it
pays the app's own costs. An index setup is followed in the option the desk had picked for it.

A setup that never got a stop, a contract or a size, or whose prices were not kept, cannot be
followed and is counted apart. Numbers for a person and the review: nothing reads them to decide
a trade or to change a setting.
"""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, Literal, cast

import structlog

from src.engine.daytrade import derivatives as dv
from src.engine.daytrade import exit_plan
from src.engine.daytrade.market import NSE_FLAT_BY, Bar
from src.engine.paper_trading.market_hours import IST
from src.models.orchestrator_decision import OrchestratorDecision
from src.orchestrator import instruments as ins
from src.orchestrator.playbooks import Signal
from src.orchestrator.trading import TICK, Limits, Trader, bar_exit, position_from

logger = structlog.get_logger(__name__)

NOT_FOLLOWED = {
    "no_plan": "without a workable stop",
    "no_contract": "without a contract to price",
    "no_size": "too big for the limits",
    "no_prices": "without recorded prices",
}
Key = tuple[date, str, str]  # a stock's playbook on a day


@dataclass(frozen=True)
class Outcome:
    day: date
    symbol: str
    playbook: str
    side: str
    at: datetime
    why: str  # the step and verdict that refused it
    net: float
    r: float
    exit: str


def by_setup(decisions: Iterable[OrchestratorDecision]) -> dict[Key, list[OrchestratorDecision]]:
    """Each setup's decisions in order: only setups whose signal was seen, in time or too late."""
    found: dict[Key, list[OrchestratorDecision]] = defaultdict(list)
    for d in sorted(decisions, key=lambda x: x.at):
        if d.symbol and d.playbook:
            found[(d.day, d.symbol, d.playbook)].append(d)
    return {
        key: ds
        for key, ds in found.items()
        if any(d.step == "signal" and d.verdict in ("seen", "stale") for d in ds)
    }


def _why(ds: Sequence[OrchestratorDecision]) -> str:
    from src.orchestrator.reports import SKIP_WORDS

    said = [f"{d.step}/{d.verdict}" for d in ds if (d.step, d.verdict) in SKIP_WORDS]
    return said[-1] if said else "not said"


def follow(
    key: Key, ds: Sequence[OrchestratorDecision], bars: Sequence[Bar], lim: Limits
) -> Outcome | str:
    """What a refused setup would have made, or which of `NOT_FOLLOWED` it is."""
    day, symbol, playbook = key
    planned = next((d for d in reversed(ds) if (d.step, d.verdict) == ("exit_plan", "set")), None)
    if planned is None:
        return "no_plan"
    levels = planned.details
    at = planned.at.astimezone(IST).replace(tzinfo=None) if planned.at.tzinfo else planned.at
    side: Literal["buy", "sell"] = "buy" if levels["stop"] < levels["entry"] else "sell"
    position = ins.equity(symbol)
    if symbol in dv.INDICES or lim.instrument != "cash":
        chosen = next(
            (d for d in reversed(ds) if (d.step, d.verdict) == ("instrument", "chosen")), None
        )
        state = (chosen.details or {}).get("position") if chosen else None
        if state is None:
            return "no_contract"
        row = SimpleNamespace(symbol=symbol, details={"position": state})
        position = position_from(cast(Any, row))
    plan = exit_plan.plan_exit(
        float(levels["entry"]),
        side=side,
        tick=TICK,
        stop_rule="price",
        stop_param=float(levels["stop"]),
        target_param=float(levels["r"]),
        entry_time=at.time(),
        flat_by=NSE_FLAT_BY,
    )
    signal = Signal(symbol, cast(Any, playbook), side, at, plan.entry, plan.stop, "", "")
    sized = Trader.sized_alone(signal, plan, position, at, lim)
    if isinstance(sized, str):
        return "no_size"
    quantity, max_loss = sized
    after = [b for b in bars if b.start >= at]
    flat_at = datetime.combine(day, NSE_FLAT_BY)
    for bar in after:
        out = bar_exit(bar, side, plan.stop, plan.target, flat_at)
        if out is None:
            continue
        price, reason = out
        exit_at = bar.start + timedelta(minutes=1)
        paid = ins.entry_value(position, plan.entry, at)
        gross = (position.unit_value(price, exit_at) - paid) * quantity * position.side_sign(side)
        costs = position.costs(plan.entry, at, quantity, opening=True, side=side)
        costs += position.costs(price, exit_at, quantity, opening=False, side=side)
        net = gross - costs
        return Outcome(day, symbol, playbook, side, at, _why(ds), net, net / max_loss, reason)
    return "no_prices"  # they stop before the trade would have ended


def summary(found: Sequence[Outcome], missed: Mapping[str, int], *, rows: bool) -> dict[str, Any]:
    """The numbers kept with a report."""
    playbooks: dict[str, dict[str, float]] = defaultdict(
        lambda: {"followed": 0, "won": 0, "net": 0.0}
    )
    for o in found:
        mine = playbooks[o.playbook]
        mine["followed"] += 1
        mine["won"] += int(o.net > 0)
        mine["net"] = round(mine["net"] + o.net, 2)
    out: dict[str, Any] = {
        "setups": len(found) + sum(missed.values()),
        "followed": len(found),
        "won": sum(o.net > 0 for o in found),
        "net": round(sum(o.net for o in found), 2),
        "avg_r": round(sum(o.r for o in found) / len(found), 2) if found else None,
        "not_followed": {k: missed[k] for k in NOT_FOLLOWED if missed.get(k)},
        "by_playbook": dict(playbooks),
    }
    if rows:
        out["rows"] = [
            {
                "symbol": o.symbol, "playbook": o.playbook, "side": o.side, "at": f"{o.at:%H:%M}",
                "why": o.why, "net": round(o.net, 2), "r": round(o.r, 2), "exit": o.exit,
            }
            for o in sorted(found, key=lambda o: o.net, reverse=True)
        ]  # fmt: skip
    return out


def words(n: Mapping[str, Any] | None) -> str | None:
    """The report's line."""
    if not n or not n["setups"]:
        return None
    missed = sum(n["not_followed"].values())
    apart = ", ".join(f"{c} {NOT_FOLLOWED[k]}" for k, c in n["not_followed"].items())
    if not n["followed"]:
        return f"What the refused setups would have made is not known: {apart}."
    net, rs = round(n["net"]), f"₹{abs(n['net']):,.0f}"
    so = (
        f"so refusing them {'cost' if net > 0 else 'saved'} {rs}"
        if net
        else "so nothing was lost by it"
    )
    line = (
        f"Had the refused setups been traded: {n['won']} of {n['followed']} would have won, "
        f"{'+' if net > 0 else '-' if net < 0 else ''}{rs} after costs in all "
        f"({n['avg_r']:+.2f}R each on average), {so}."
    )
    return f"{line} {missed} more could not be followed ({apart})." if missed else line


def _read_day(day: date, symbols: Iterable[str]) -> dict[str, list[Bar]]:
    """The day's one-minute prices: the kept session's, or the Screener's own while it is not kept
    yet (it is written a minute after the close)."""
    from src.orchestrator.replay import store_for
    from src.orchestrator.sources import LiveScreenerSource

    source = store_for(day) or LiveScreenerSource()
    end = datetime.combine(day, time(15, 30))
    return {s: source.minute_bars(day, s, end) for s in symbols}


async def outcomes(
    decisions: Iterable[OrchestratorDecision], *, rows: bool = True
) -> dict[str, Any] | None:
    """The refused setups among `decisions`, followed; None when none was refused, or when it
    could not be worked out (a report is never held up by it)."""
    setups = {
        key: ds for key, ds in by_setup(decisions).items() if not any(d.step == "order" for d in ds)
    }
    if not setups:
        return None
    try:
        lim = Limits.resolve()
        found: list[Outcome] = []
        missed: Counter[str] = Counter()
        for day in sorted({k[0] for k in setups}):
            mine = {k: ds for k, ds in setups.items() if k[0] == day}
            bars = await asyncio.to_thread(_read_day, day, {k[1] for k in mine})
            for key, ds in mine.items():
                result = follow(key, ds, bars.get(key[1]) or [], lim)
                if isinstance(result, str):
                    missed[result] += 1
                else:
                    found.append(result)
        return summary(found, missed, rows=rows)
    except Exception:  # noqa: BLE001 - the report goes out without it
        logger.exception("orchestrator.refused_outcomes_failed")
        return None
