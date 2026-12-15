"""A plain-language account of what one agent is doing, from what the app really recorded.

The old console had a per-agent "what is this agent doing" sentence. This builds one the same way
every figure here is built: from rows that exist, never from a model's guess. It reads the agent's
settings, its heartbeat self-checks and its decisions in the orchestrator's log, and says what
they show, including what is missing (no data source, no heartbeat, no decisions) instead of
staying silent about it. The composing is pure; the route gathers the facts.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

LineKind = Literal["state", "heartbeat", "work", "gap"]


@dataclass(frozen=True, slots=True)
class HeartbeatFact:
    status: str  # "ok" or "alert"
    checked_at: datetime


@dataclass(frozen=True, slots=True)
class DecisionFact:
    """One of the agent's decisions in the orchestrator's decision log."""

    step: str
    verdict: str
    reason: str
    at: datetime


@dataclass(frozen=True, slots=True)
class NarrationFacts:
    display_name: str
    enabled: bool
    can_disable: bool
    heartbeat_enabled: bool
    skills: tuple[str, ...]
    has_data_source: bool
    heartbeats: Sequence[HeartbeatFact]  # newest first
    decisions: Sequence[DecisionFact]  # newest first
    now: datetime


@dataclass(frozen=True, slots=True)
class NarrationLine:
    kind: LineKind
    text: str


def ago(now: datetime, then: datetime) -> str:
    """`just now`, `5 minutes ago`, `3 hours ago`, `2 days ago`."""
    seconds = max(0, int((now - then).total_seconds()))
    for unit, size in (("day", 86_400), ("hour", 3_600), ("minute", 60)):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def narrate(facts: NarrationFacts) -> list[NarrationLine]:
    name = facts.display_name
    lines: list[NarrationLine] = []

    if facts.enabled:
        lines.append(NarrationLine("state", f"{name} is switched on."))
    else:
        lines.append(NarrationLine("state", f"{name} is switched off, so it takes no work."))
    if not facts.can_disable:
        lines.append(
            NarrationLine("state", "It cannot be switched off: governance and safety depend on it.")
        )
    if facts.skills:
        skills = ", ".join(sorted(facts.skills))
        lines.append(
            NarrationLine("state", f"It may use {_plural(len(facts.skills), 'skill')}: {skills}.")
        )
    else:
        lines.append(NarrationLine("state", "It has been granted no skills."))

    if not facts.has_data_source:
        lines.append(
            NarrationLine(
                "gap",
                "No data for its subject has been fetched yet (company results come from NSE, "
                "macro figures from MOSPI and RBI), so it reports nothing rather than a made-up "
                "figure.",
            )
        )

    if not facts.heartbeat_enabled:
        lines.append(
            NarrationLine("heartbeat", "Its heartbeat check is off, so it records no self-checks.")
        )
    elif not facts.heartbeats:
        lines.append(
            NarrationLine("heartbeat", "Its heartbeat check is on, but none has been recorded yet.")
        )
    else:
        latest = facts.heartbeats[0]
        lines.append(
            NarrationLine(
                "heartbeat",
                f"Its last self-check was {ago(facts.now, latest.checked_at)} and found "
                f"{'an alert' if latest.status == 'alert' else 'nothing wrong'}.",
            )
        )
        alerts = sum(1 for h in facts.heartbeats if h.status == "alert")
        if alerts:
            lines.append(
                NarrationLine(
                    "heartbeat",
                    f"{alerts} of its last {_plural(len(facts.heartbeats), 'self-check')} raised "
                    "an alert.",
                )
            )

    if not facts.decisions:
        lines.append(
            NarrationLine("work", "It has made no decision for the orchestrator in the last week.")
        )
    else:
        days = len({d.at.date() for d in facts.decisions})
        lines.append(
            NarrationLine(
                "work",
                f"It made the last {_plural(len(facts.decisions), 'decision')} shown here for the "
                f"orchestrator over {_plural(days, 'day')}.",
            )
        )
        newest = facts.decisions[0]
        lines.append(
            NarrationLine(
                "work",
                f"The newest ({newest.step.replace('_', ' ')}: {newest.verdict}), "
                f"{ago(facts.now, newest.at)}: {newest.reason}",
            )
        )

    return lines
