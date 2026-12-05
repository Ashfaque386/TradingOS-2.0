"""Every threshold the Screener's detectors and score use, named once.

Each one is defined, with its reason and its documented alternative, in
docs/orderblock-analysis.md section 2 and docs/screener-method.md. They are starting priors, to be
calibrated by the validation plan (section 2.12), not fitted values.
"""

# 2.1 swing points: bars on each side of a pivot. A swing is known `SWING_K` bars after it.
SWING_K = 3

# Wilder's ATR period, for both the 1-minute series and the daily one.
ATR_PERIOD = 14

# 2.2 structure: a close must clear the swing level by this many 1-minute ATRs to count as a break.
BREAK_EPSILON_ATR = 0.05

# 2.3 order blocks
OB_LOOKBACK_BARS = 10  # how far before the impulse's origin to look for the opposing candle
OB_DISPLACEMENT_ATR = 1.0  # the impulse must travel this many 1-minute ATRs

# 2.5 liquidity
LIQUIDITY_TOLERANCE_ATR = 0.10  # tau: swings this close (in 1-minute ATRs) are "equal"
LIQUIDITY_CONFIRM_BARS = 3  # a sweep closes back inside within, a break stays beyond for, 3 bars
OPENING_RANGE_BARS = 15  # 09:15-09:29

# 2.6 support and resistance: how many levels on each side of the price
LEVELS_PER_SIDE = 2

# 2.7 strength score
WARM_UP_BARS = 15  # every score is null before 09:30
CHOP_ER_THRESHOLD = 0.30  # Kaufman's efficiency ratio below this scores 0
MIN_COMPONENTS = 3  # fewer than this many of the five computable: the score is null
OI_FALLING_FACTOR = 0.4  # falling OI (covering / unwinding) counts for less than a build-up
MOMENTUM_FULL_ATR = 0.5  # half a daily ATR beyond VWAP is a full momentum component
RVOL_FULL = 2.0  # twice the usual volume to this minute is a full volume component
# volatility regime, a trapezoid on R = day range / daily ATR:
# 0 at R <= 0.5, 1 from 1.0 to 2.0, 0 again at R >= 3.0
REGIME_RISE_START = 0.5
REGIME_FULL_START = 1.0
REGIME_FULL_END = 2.0
REGIME_FALL_END = 3.0

WEIGHTS: dict[str, float] = {
    "oi": 0.25,
    "momentum": 0.25,
    "price_action": 0.20,
    "volume": 0.15,
    "volatility": 0.15,
}

# 2.8 ranking
BOARD_SIZE = 20

# 2.10 sector lead/lag
SECTOR_MIN_MEMBERS = 3
SECTORS_SHOWN = 2  # leading and lagging

# 2.11 data quality
STALE_AFTER_MINUTES = 2  # a symbol whose newest bar is older than this is left out
PARTIAL_DATA_SHARE = 0.20  # more than this share of the universe stale: the board is "partial"
