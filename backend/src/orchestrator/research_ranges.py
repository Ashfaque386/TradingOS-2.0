"""What the evening research may try, and how far: the operator's own ranges.

One entry per setting a study may change (`LEVERS`): whether it may be tried at all, and the lowest
and highest value. The fixed steps of a study and the optimization agent's ideas both stay inside
them (src.orchestrator.research), so nothing outside is ever tested, let alone proposed. They are
set on Strategy > Research, by an administrator, and written to the audit log.

A range can never be wider than what the setting itself takes: an operating value's own limits
(src.core.operator_settings), or, for the largest position, its approved ceiling
(src.orchestration.risk_limit_catalog). The ceiling, the money limits and everything about live
trading are not here, so no study can reach them.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.core import operator_settings as ops
from src.core.config import get_settings
from src.models.operator_setting import OperatorSetting
from src.orchestration.risk_limit_catalog import POSITION_LIMIT, highest_allowed, limit_spec

KEY = "research_ranges"


@dataclass(frozen=True, slots=True)
class Lever:
    key: str  # the trading step's name for it (src.orchestrator.trading.Limits)
    setting: str  # the operating value, or the risk limit, it changes
    words: str  # as a study names it
    low: float | None = None  # the range it starts with; None for a choice
    high: float | None = None
    decimals: int = 2

    @property
    def is_choice(self) -> bool:
        return self.low is None

    @property
    def is_risk_limit(self) -> bool:
        return self.setting == POSITION_LIMIT

    @property
    def choices(self) -> tuple[str, ...]:
        return ops.entry_for(self.setting).choices if self.is_choice else ()

    @property
    def bounds(self) -> tuple[float, float]:
        """The furthest any range may go."""
        if self.is_risk_limit:
            spec = limit_spec(self.setting)
            assert spec is not None
            return spec.minimum, highest_allowed(spec)
        entry = ops.entry_for(self.setting)
        assert entry.minimum is not None and entry.maximum is not None
        return entry.minimum, entry.maximum


LEVERS: tuple[Lever, ...] = (
    Lever("target_r", "orchestrator_target_r", "target", 1.0, 4.0),
    Lever("stop_buffer_atr", "orchestrator_stop_buffer_atr", "stop buffer", 0.0, 1.0),
    Lever("min_edge", "orchestrator_min_edge", "minimum edge", -10.0, 20.0, 1),
    Lever(
        "min_expected_r", "orchestrator_min_expected_r", "least expected R after costs", -0.2, 0.5
    ),
    Lever("max_cost_r", "orchestrator_max_cost_r", "most costs, in R", 0.1, 1.0),
    Lever("min_stop_pct", "orchestrator_min_stop_pct", "least stop distance", 0.1, 1.5),
    Lever("max_position_pct", POSITION_LIMIT, "position cap", 5.0, 25.0, 0),
    Lever("skip_playbook", "orchestrator_skip_playbook", "playbook left out"),
    Lever("allow_short", "orchestrator_allow_short", "short selling"),
    Lever("instrument", "orchestrator_instrument", "what setups are traded with"),
    Lever("index_instrument", "orchestrator_index_instrument", "what index setups are traded with"),
)
BY_KEY = {lever.key: lever for lever in LEVERS}


@dataclass(frozen=True, slots=True)
class Range:
    on: bool = True
    low: float | None = None
    high: float | None = None


class RangeRefused(ValueError):
    """The ranges cannot be kept; the message says why, in words."""


def _number(lever: Lever, raw: Any, which: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        raise RangeRefused(f"{label(lever)}: the {which} must be a number.")
    return float(raw)


def label(lever: Lever) -> str:
    if lever.is_risk_limit:
        spec = limit_spec(lever.setting)
        assert spec is not None
        return spec.label
    return ops.entry_for(lever.setting).label


def clean(raw: Any) -> dict[str, dict[str, Any]]:
    """The ranges as they are kept, or `RangeRefused`. A setting left out keeps what it starts
    with."""
    if not isinstance(raw, Mapping):
        raise RangeRefused("The ranges must be given setting by setting.")
    if unknown := sorted(set(raw) - set(BY_KEY)):
        raise RangeRefused(f"Not a setting the research may change: {', '.join(unknown)[:200]}.")
    out: dict[str, dict[str, Any]] = {}
    for key, given in raw.items():
        lever = BY_KEY[key]
        if not isinstance(given, Mapping) or not isinstance(given.get("on"), bool):
            raise RangeRefused(f"{label(lever)}: say whether it may be tried.")
        if lever.is_choice:
            out[key] = {"on": given["on"]}
            continue
        low, high = (
            _number(lever, given.get("low"), "lowest"),
            _number(lever, given.get("high"), "highest"),
        )
        least, most = lever.bounds
        if low < least or high > most:
            raise RangeRefused(f"{label(lever)}: the range must stay within {least:g} to {most:g}.")
        if low >= high:
            raise RangeRefused(f"{label(lever)}: the lowest must be under the highest.")
        out[key] = {"on": given["on"], "low": low, "high": high}
    return out


def current() -> dict[str, Range]:
    """Every setting's range now, never past what the setting itself takes."""
    saved = get_settings().research_ranges
    out = {}
    for lever in LEVERS:
        kept = saved.get(lever.key) or {}
        on = bool(kept.get("on", True))
        if lever.is_choice:
            out[lever.key] = Range(on)
            continue
        least, most = lever.bounds
        assert lever.low is not None and lever.high is not None
        low = max(least, float(kept.get("low", lever.low)))
        out[lever.key] = Range(on, low, min(most, float(kept.get("high", lever.high))))
    return out


def allows(ranges: Mapping[str, Range], key: str, value: Any) -> bool:
    lever, allowed = BY_KEY.get(key), ranges.get(key)
    if lever is None or allowed is None or not allowed.on:
        return False
    if lever.is_choice:
        return value in lever.choices
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    low, high = allowed.low, allowed.high
    return low is not None and high is not None and low <= value <= high


def set_now(ranges: Mapping[str, Any]) -> None:
    get_settings().research_ranges = dict(ranges)


async def apply_stored(session_factory: async_sessionmaker[AsyncSession]) -> bool:
    """At startup: the saved ranges, if there are any and they still make sense."""
    async with session_factory() as db:
        row = (
            await db.execute(select(OperatorSetting).where(OperatorSetting.key == KEY))
        ).scalar_one_or_none()
    if row is None:
        return False
    try:
        set_now(clean(row.value))
    except RangeRefused as exc:
        ops.logger.warning("research_ranges.stored_value_skipped", reason=str(exc))
        return False
    return True
