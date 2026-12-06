"""The strength score, 0 to 100 (docs/orderblock-analysis.md 2.7).

It answers one question: how strong, clean and confirmed is this stock's intraday move in one
direction, right now? It is analytics, not a forecast and not advice.

1. **Warm-up**: before 09:30 (fewer than 15 bars) the score is null, "warming up".
2. **Direction** d: +1 when the latest structure event is bullish and the price is above VWAP, -1
   when it is bearish and below; otherwise 0 and the score is 0, "no clear direction".
3. **Chop gate**: Kaufman's efficiency ratio over the session below 0.30 scores 0, "choppy".
4. **Five components**, each mapped to [0, 1], weights 0.25 / 0.25 / 0.20 / 0.15 / 0.15:
   OI build-up, momentum beyond VWAP in daily ATRs, price action (structure and place in the
   day's range), time-of-day relative volume, and the volatility regime (a trapezoid on the day's
   range in daily ATRs).
5. **Combine**: round(100 x sum(w x s) / sum(w)) over the components that could be computed. One
   that cannot (no futures OI, too little history, no daily ATR) is left out and named. With fewer
   than 3 of the 5, the score is null, "insufficient data", never 0.
"""

from dataclasses import dataclass, field
from typing import Literal

from src.engine.screener.params import (
    CHOP_ER_THRESHOLD,
    MIN_COMPONENTS,
    MOMENTUM_FULL_ATR,
    OI_FALLING_FACTOR,
    REGIME_FALL_END,
    REGIME_FULL_END,
    REGIME_FULL_START,
    REGIME_RISE_START,
    RVOL_FULL,
    WARM_UP_BARS,
    WEIGHTS,
)

ScoreState = Literal["scored", "warming_up", "no_direction", "choppy", "insufficient_data"]

COMPONENT_LABELS: dict[str, str] = {
    "oi": "OI",
    "momentum": "momentum",
    "price_action": "price action",
    "volume": "volume",
    "volatility": "volatility",
}


@dataclass(frozen=True, slots=True)
class ScoreInputs:
    bars_seen: int  # completed bars of the session so far
    close: float
    session_open: float
    day_high: float
    day_low: float
    vwap: float | None
    efficiency_ratio: float | None
    last_event_direction: int  # of the latest BOS/CHoCH; 0 when there has been none
    daily_atr: float | None = None
    rvol: float | None = None
    oi_now: float | None = None  # near + next month futures combined
    oi_prev_close: float | None = None
    oi_median_abs_change: float | None = None  # median |daily OI change %| over 20 sessions


@dataclass(frozen=True, slots=True)
class ScoreResult:
    state: ScoreState
    score: int | None
    direction: int
    components: dict[str, float | None] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    efficiency_ratio: float | None = None
    rvol: float | None = None

    @property
    def reason(self) -> str:
        if self.state == "warming_up":
            return "warming up (scores start at 09:30)"
        if self.state == "no_direction":
            return "no clear direction"
        if self.state == "choppy":
            return "choppy"
        if self.state == "insufficient_data":
            return "insufficient data: " + ", ".join(f"no {m}" for m in self.missing)
        if self.missing:
            return "partial: " + ", ".join(f"no {m}" for m in self.missing)
        return ""


def clip01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


def direction_of(inputs: ScoreInputs) -> int:
    if inputs.vwap is None or inputs.last_event_direction == 0:
        return 0
    if inputs.last_event_direction == 1 and inputs.close > inputs.vwap:
        return 1
    if inputs.last_event_direction == -1 and inputs.close < inputs.vwap:
        return -1
    return 0


def oi_component(inputs: ScoreInputs) -> float | None:
    now, prev, med = inputs.oi_now, inputs.oi_prev_close, inputs.oi_median_abs_change
    if now is None or prev is None or med is None or prev <= 0 or med <= 0:
        return None
    change = (now - prev) / prev
    if change > 0:  # a build-up in the direction the price is going
        return clip01(change / (2 * med))
    return OI_FALLING_FACTOR * clip01(-change / (2 * med))  # covering or unwinding


def momentum_component(inputs: ScoreInputs, d: int) -> float | None:
    if inputs.daily_atr is None or inputs.daily_atr <= 0 or inputs.vwap is None:
        return None
    return clip01(d * (inputs.close - inputs.vwap) / inputs.daily_atr / MOMENTUM_FULL_ATR)


def price_action_component(inputs: ScoreInputs, d: int) -> float | None:
    span = inputs.day_high - inputs.day_low
    if span <= 0:
        return None
    position = (
        (inputs.close - inputs.day_low) / span
        if d == 1
        else (inputs.day_high - inputs.close) / span
    )
    structure = 1.0 if inputs.last_event_direction == d else 0.0
    return 0.5 * structure + 0.5 * clip01(position)


def volume_component(inputs: ScoreInputs) -> float | None:
    if inputs.rvol is None:
        return None
    return clip01((inputs.rvol - 1.0) / (RVOL_FULL - 1.0))


def regime(r: float) -> float:
    """0 at R <= 0.5, rising to 1 at R = 1.0, 1 up to R = 2.0, falling to 0 at R >= 3.0: not yet
    moving scores low, and so does a day already stretched far past its usual range."""
    if r <= REGIME_RISE_START or r >= REGIME_FALL_END:
        return 0.0
    if r < REGIME_FULL_START:
        return (r - REGIME_RISE_START) / (REGIME_FULL_START - REGIME_RISE_START)
    if r <= REGIME_FULL_END:
        return 1.0
    return (REGIME_FALL_END - r) / (REGIME_FALL_END - REGIME_FULL_END)


def volatility_component(inputs: ScoreInputs) -> float | None:
    if inputs.daily_atr is None or inputs.daily_atr <= 0:
        return None
    return regime((inputs.day_high - inputs.day_low) / inputs.daily_atr)


def score(inputs: ScoreInputs) -> ScoreResult:
    er = inputs.efficiency_ratio
    if inputs.bars_seen < WARM_UP_BARS:
        return ScoreResult("warming_up", None, 0, efficiency_ratio=er, rvol=inputs.rvol)
    d = direction_of(inputs)
    if d == 0:
        return ScoreResult("no_direction", 0, 0, efficiency_ratio=er, rvol=inputs.rvol)
    if er is None or er < CHOP_ER_THRESHOLD:
        return ScoreResult("choppy", 0, d, efficiency_ratio=er, rvol=inputs.rvol)
    components: dict[str, float | None] = {
        "oi": oi_component(inputs),
        "momentum": momentum_component(inputs, d),
        "price_action": price_action_component(inputs, d),
        "volume": volume_component(inputs),
        "volatility": volatility_component(inputs),
    }
    missing = tuple(COMPONENT_LABELS[k] for k, v in components.items() if v is None)
    present = {k: v for k, v in components.items() if v is not None}
    if len(present) < MIN_COMPONENTS:
        return ScoreResult("insufficient_data", None, d, components, missing, er, inputs.rvol)
    total = sum(WEIGHTS[k] * v for k, v in present.items()) / sum(WEIGHTS[k] for k in present)
    return ScoreResult("scored", round(100 * total), d, components, missing, er, inputs.rvol)
