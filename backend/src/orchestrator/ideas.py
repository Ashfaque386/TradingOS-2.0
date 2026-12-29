"""The optimization agent's part in a study: which changes are worth trying next.

It is asked once in a study, after the current settings and the fixed steps have been played. It
sees how they did over the **older half** of the days only, broken down by playbook, side, hour and
exit, and answers with a few single changes. From there everything is plain code: an idea is kept
only when it names a setting the operator lets the research change, inside its range
(src.orchestrator.research_ranges); it is then played like any other variant, and can be proposed
only on what it did in the newer half, which the agent was never shown.

So the model chooses what to test. It cannot decide what is true, what is proposed, or change
anything (rule 2). No model, the agent switched off, or an answer that cannot be read: the study
goes on without ideas and says so.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core.config import get_settings
from src.models.research import ResearchStudy
from src.orchestrator import agents
from src.orchestrator import research_ranges as ranges

if TYPE_CHECKING:
    from src.orchestrator.research import Results, Variant

logger = structlog.get_logger(__name__)

AGENT = "optimization-agent"
# Nobody waits for a study, and this question is worth a long think: deepseek-v4-pro took 258 s over
# it (27 Dec 2026). What is left after a model that never answers is the next one's.
ANSWER_SECONDS = 600.0
TIMEOUT_SECONDS = 720.0
MAX_WHY_CHARS = 240
MIN_GROUP = 5  # a breakdown of fewer trades than this is noise, and the agent would chase it
MEANS = {
    "target_r": "how far the target is, in multiples of the stop's distance",
    "stop_buffer_atr": "room between an order block and the stop, in average minute ranges",
    "min_edge": "points by which the odds of the target must beat break-even",
    "min_expected_r": "least average result a setup's odds must show, in R after costs",
    "max_cost_r": "most of a trade's risk its costs may take",
    "min_stop_pct": "closest a stop may be, % of the price; a nearer one is moved out",
    "max_position_pct": "largest position, % of the capital; a bigger one spreads the fixed costs",
    "skip_playbook": "one playbook left out altogether",
    "allow_short": "whether setups that point down are traded",
    "instrument": "what a stock's setup is traded with",
    "index_instrument": "what a NIFTY or BANKNIFTY setup is traded with; fits is its future or, "
    "when that is too big, one option",
}


# ---------------------------------------------------------------- what it is shown


def _r(x: float | None) -> str:
    return "no trades" if x is None else f"{x:+.2f}R"


def _groups(records: Sequence[Mapping[str, Any]]) -> list[str]:
    from src.orchestrator.research import score

    by: dict[str, Callable[[Mapping[str, Any]], str]] = {
        "playbook": lambda rec: str(rec.get("playbook")),
        "side": lambda rec: str(rec.get("side")),
        "traded as": lambda rec: str(rec.get("instrument")),
        "hour of entry": lambda rec: str(rec.get("entered") or "?")[:2],
        "exit": lambda rec: str(rec.get("exit_reason")),
    }
    lines = []
    for name, of in by.items():
        found: dict[str, list[Mapping[str, Any]]] = {}
        for rec in records:
            found.setdefault(of(rec), []).append(rec)
        said = [
            f"{key} {_r(score(recs)['avg_r'])} over {len(recs)}"
            for key, recs in sorted(found.items())
            if len(recs) >= MIN_GROUP
        ]
        if said:
            lines.append(f"By {name}: " + "; ".join(said) + ".")
    return lines


def _where(key: str, now: Any, allowed: ranges.Range) -> str:
    lever = ranges.BY_KEY[key]
    at = "off" if now is None else now if isinstance(now, str) else f"{now:g}"
    if lever.is_choice:
        others = [c for c in lever.choices if c != now]
        return f'- "{key}": {MEANS[key]}. Now "{at}"; may be {json.dumps(others)}.'
    return f'- "{key}": {MEANS[key]}. Now {at}; from {allowed.low:g} to {allowed.high:g}.'


def task(
    results: Results,
    shown: Sequence[date],
    current: Mapping[str, Any],
    allowed: Mapping[str, ranges.Range],
    lately: Sequence[str],
    most: int,
) -> str:
    from src.orchestrator.research import score

    def over(name: str) -> list[dict[str, Any]]:
        return [rec for d in shown for rec in results[name].get(d, [])]

    now = score(over("current"))
    lines = [
        "You choose experiments for an Indian intraday trading desk (NSE). Fixed code finds the "
        "setups and trades them; a study replays past days with one setting changed at a time. "
        "R is what a trade risks at its stop; every result is after costs.",
        f"The current settings over {len(shown)} past days: {now['trades']} trades, {now['won']} "
        f"won, {_r(now['avg_r'])} a trade (before costs {_r(now['gross_r'])}, costs "
        f"{now['cost_r'] or 0:.2f}R), worst losing run {now['worst_run_r']:g}R.",
        *_groups(over("current")),
        "Already tried on the same days, one change each:",
    ]
    for name in results:
        if name != "current":
            s = score(over(name))
            lines.append(f"- {name}: {_r(s['avg_r'])} over {s['trades']} trades")
    if lately:
        lines.append("Your ideas from the last studies: " + "; ".join(lately) + ".")
    lines.append("The settings you may change, one an idea:")
    lines += [_where(k, current.get(k), a) for k, a in allowed.items() if a.on]
    lines.append(
        f"Suggest at most {most} changes worth testing next that are not in the lists above, each "
        "for a reason you can see in these numbers. Few trades say little. They are tested on "
        "newer days you are not shown, so an idea that only fits these days will fail. Answer "
        'with JSON only: [{"setting": "target_r", "value": 1.75, "why": "one short sentence"}]'
    )
    return "\n".join(lines)


# ---------------------------------------------------------------- what it answers


def _items(text: str) -> list[Any]:
    """The first JSON list in the answer, whatever is written around it."""
    start = text.find("[")
    while start != -1:
        try:
            found, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            start = text.find("[", start + 1)
            continue
        return found if isinstance(found, list) else []
    return []


def read(
    text: str,
    tried: Mapping[str, Variant],
    current: Mapping[str, Any],
    allowed: Mapping[str, ranges.Range],
    most: int,
) -> list[dict[str, Any]]:
    """The answer as ideas, each kept or refused with why. Nothing of it is trusted: a setting,
    a value and a sentence are taken, and only what the ranges allow is played."""
    from src.orchestrator.research import named

    out: list[dict[str, Any]] = []
    names = set(tried)
    for item in _items(text)[:most]:
        if not isinstance(item, Mapping):
            continue
        key, value = str(item.get("setting") or "")[:40], item.get("value")
        why = " ".join(str(item.get("why") or "").split())[:MAX_WHY_CHARS]
        lever = ranges.BY_KEY.get(key)
        idea: dict[str, Any] = {"name": key, "key": key, "value": None, "why": why, "refused": None}
        out.append(idea)
        if lever is None:
            idea["refused"] = "not a setting the research may change"
            continue
        idea["name"] = ranges.label(lever)
        if lever.is_choice:
            if value not in lever.choices:
                idea["refused"] = "not one of its choices"
                continue
        else:
            if isinstance(value, bool) or not isinstance(value, int | float):
                idea["refused"] = "not a number"
                continue
            if not math.isfinite(value):
                idea["refused"] = "not a number"
                continue
            value = round(float(value), lever.decimals) + 0.0
        idea["value"] = value
        if not ranges.allows(allowed, key, value):
            idea["refused"] = "outside the range set for it"
            continue
        variant = named(key, value)
        idea["name"] = variant.name
        if value == current.get(key):
            idea["refused"] = "already the setting"
        elif variant.name in names:
            idea["refused"] = "already tried in this study"
        else:
            names.add(variant.name)
    return out


# ---------------------------------------------------------------- asking


async def _recent(db: AsyncSession, days: int) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = await db.execute(
        select(ResearchStudy.results)
        .where(ResearchStudy.status == "done", ResearchStudy.started_at >= since)
        .order_by(ResearchStudy.started_at.desc())
    )
    found: list[dict[str, Any]] = []
    for (results,) in rows.all():
        kept = results.get("ideas") if isinstance(results, dict) else None
        found += [i for i in kept or [] if i.get("refused") is None]
    return found


async def tried_lately(db: AsyncSession) -> int:
    """How many of its ideas the last 30 days' finished studies tested."""
    return len(await _recent(db, 30))


async def ask(
    session_factory: async_sessionmaker[AsyncSession],
    results: Results,
    shown: Sequence[date],
    tried: Mapping[str, Variant],
    current: Mapping[str, Any],
    allowed: Mapping[str, ranges.Range],
) -> tuple[list[dict[str, Any]], str | None]:
    """(its ideas, and why there are none when there are none). Never raises."""
    most = get_settings().orchestrator_research_ideas
    if most < 1:
        return [], "The AI is asked for no changes (Settings > Trading desk)."
    try:
        async with session_factory() as db:
            # names only: how they did would tell it about days it is not to be shown
            lately = list(dict.fromkeys(str(i["name"]) for i in await _recent(db, 7)))[:12]
        words = task(results, shown, current, allowed, lately, most)
        answer = await agents.ask(AGENT, words, timeout=TIMEOUT_SECONDS, each=ANSWER_SECONDS)
        if answer is None:
            return [], "The optimization agent gave no answer: it is off, or no AI model answered."
        found = read(answer, tried, current, allowed, most)
    except Exception:  # noqa: BLE001 - a study is worth finishing without ideas
        logger.exception("orchestrator.research_ideas_failed")
        return [], "The optimization agent could not be asked."
    return found, None if found else "The optimization agent suggested nothing that could be read."


def report_lines(ideas: Sequence[Mapping[str, Any]], note: str | None) -> list[str]:
    """Its ideas in the study's written report."""
    if not ideas:
        return [note] if note else []
    lines = []
    for idea in ideas:
        if idea["refused"]:
            lines.append(f"Suggested by the optimization agent and not tried ({idea['refused']}).")
            continue
        s, now = idea["unseen"], idea["current_unseen"]
        lines.append(
            f"Suggested by the optimization agent, {idea['name']}: {_r(s['avg_r'])} over "
            f"{s['trades']} trades on the days it was not shown, against {_r(now['avg_r'])}."
        )
    return lines
