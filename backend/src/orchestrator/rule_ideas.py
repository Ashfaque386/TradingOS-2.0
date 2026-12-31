"""The optimization agent's part in the rule tests: which rule and settings to try next.

It sees the rules there are, the range of each setting, and how every test so far did over the four
**shown** years. It is never told what a hidden year held, or that one was opened. Its answer is
read as data: a rule it names must be one of the catalogue's, every setting inside its range
(src.engine.rules.catalog.make), and plain code does the rest. It writes no code and decides
nothing (rule 2).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import structlog

from src.core.config import get_settings
from src.engine.rules import catalog
from src.models.rule_test import RuleTest
from src.orchestrator import agents
from src.orchestrator.ideas import ANSWER_SECONDS, MAX_WHY_CHARS, TIMEOUT_SECONDS, _items

logger = structlog.get_logger(__name__)

AGENT = "optimization-agent"
SHOWN = 60  # tests it is shown, the best first: more would only fill the question


def _range(name: str, s: catalog.Setting) -> str:
    if s.choices:
        return f'"{name}" ({s.words}): one of {json.dumps(list(s.choices))}'
    off = ", or null" if s.may_be_off else ""
    return f'"{name}" ({s.words}): {s.low:g} to {s.high:g} in steps of {s.step:g}{off}'


def _result(row: RuleTest) -> str:
    shown = row.results["shown"]
    said = f"- {row.rule} on {row.universe} {json.dumps(row.params, sort_keys=True)}: "
    if not shown.get("trades"):
        return said + "no trades"
    good = sum(1 for y in row.results["years"] if y["net"] > 0)
    said += (
        f"{shown['avg_r']:+.3f}R a trade after costs ({shown['gross_r']:+.3f}R before) over "
        f"{shown['trades']} trades, {good} of 4 years up"
    )
    if shown["t"] is not None:
        said += f", {shown['t']:+.1f} standard errors from zero"
    return said


def task(tried: Sequence[RuleTest], most: int) -> str:
    done = [r for r in tried if r.status == "done"]
    done.sort(key=lambda r: r.results["shown"].get("avg_r") or -9.0, reverse=True)
    lines = [
        "You choose which trading rules to test next for an Indian trading desk (NSE). Fixed code "
        "plays each on one-minute prices of about 210 F&O stocks, or NIFTY and BANKNIFTY, over "
        "four years, with every cost. R is what a trade risks at its stop. A rule is worth having "
        "when it makes money after costs in at least three of the four years and its average is "
        "three standard errors or more above zero.",
        "The rules and their settings:",
    ]
    for rule in catalog.RULES.values():
        settings = "; ".join(_range(n, s) for n, s in rule.settings.items())
        lines.append(
            f'- "{rule.key}", tested on {" or ".join(json.dumps(u) for u in rule.universes)}: '
            f"{rule.does}. Settings: {settings}."
        )
    lines.append(
        "What was tested so far, the best first:" if done else "Nothing was tested so far."
    )
    lines += [_result(r) for r in done[:SHOWN]]
    lines.append(
        f"Suggest at most {most} tests that are not in the list, each for a reason you can see in "
        "these numbers. A result that costs turn negative needs fewer, larger trades, not finer "
        "tuning. Each is also judged on a later year you are not shown, so one that only fits "
        "these years will fail. Give every setting of the rule. Answer with JSON only: "
        '[{"rule": "dip", "on": "shares", "settings": {"trend": 150, "falls": 3, "days": 5, '
        '"stop_atr": 2}, "why": "one short sentence"}]'
    )
    return "\n".join(lines)


def read(text: str, tried: Sequence[RuleTest], most: int) -> list[tuple[catalog.Test, str]]:
    """The answer as tests, with its words for each; what is not a test inside the ranges, or was
    tried before, is left out."""
    seen = {r.key for r in tried}
    out: list[tuple[catalog.Test, str]] = []
    for item in _items(text)[:most]:
        if not isinstance(item, Mapping) or not isinstance(item.get("settings"), Mapping):
            continue
        try:
            test = catalog.make(str(item.get("rule")), str(item.get("on")), item["settings"])
        except (ValueError, TypeError) as exc:
            logger.info("rule_ideas.refused", why=str(exc)[:200])
            continue
        if test.key not in seen:
            seen.add(test.key)
            why = " ".join(str(item.get("why") or "").split())[:MAX_WHY_CHARS]
            out.append((test, why))
    return out


async def ask(tried: Sequence[RuleTest]) -> list[tuple[catalog.Test, str]]:
    """Its ideas; none when it is off, does not answer, or says nothing usable. Never raises."""
    most = get_settings().orchestrator_research_ideas
    if most < 1:
        return []
    try:
        answer = await agents.ask(
            AGENT, task(tried, most), timeout=TIMEOUT_SECONDS, each=ANSWER_SECONDS
        )
        return read(answer, tried, most) if answer else []
    except Exception:  # noqa: BLE001 - the fixed list is worth testing without ideas
        logger.exception("rule_ideas.failed")
        return []
