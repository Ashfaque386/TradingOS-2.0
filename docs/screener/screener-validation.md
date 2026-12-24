# Screener validation

Written by `backend/scripts/validate_screener.py` (gap V1; the plan is analysis section 2.12, the method is `docs/screener/screener-method.md`). It replays kept sessions through the same `analyze` the live board runs, with the clock injected as each minute's cutoff, and measures what came after. **Analytics, not investment advice:** a positive result here says the score ranked moves in the past sessions, not that it will.

## The run

| | |
|---|---|
| Generated | 2026-12-08 08:58 UTC |
| Store | `data_lake/screener-validation` |
| Sessions | 60: 2026-09-08 to 2026-12-07 (60 backfilled) |
| Stocks | 218 |
| Scored minutes | every 5 min from 09:29: 917,289 stock-minutes, 27,421 of them ranked (state "scored") |
| Baselines | 13080 daily candles (stock-sessions) |
| Futures OI per minute | 0 of 60 sessions; 0 stock-minutes |
| Seed (baselines of the event studies) | 20261206 |

**The OI input is not measured:** none of these sessions recorded the futures OI at each minute (sessions kept from phase g4 on do), so the score ran without it, as the live score does when OI is missing.

## 1. Rank IC

Spearman correlation, across the stocks ranked at one minute, between each measure and the forward return in daily ATRs signed by the score's direction; a day's IC is the mean of its minutes' (minutes with at least 10 ranked stocks), and t is over days. The last third (20 sessions) is shown on its own; the weights were set before any of these sessions, so all of it is out of sample for them.

| Measure | Horizon | Days | Mean IC | t | Days > 0 | Last third: mean IC (days) |
|---|---|---|---|---|---|---|
| Total score | 15 min | 60 | 0.001 | 0.10 | 50.0% | 0.037 (20) |
| Total score | 30 min | 60 | 0.007 | 0.47 | 50.0% | 0.053 (20) |
| OI | 15 min | 0 | – | – | – | – (0) |
| OI | 30 min | 0 | – | – | – | – (0) |
| Momentum | 15 min | 60 | -0.010 | -0.67 | 45.0% | 0.014 (20) |
| Momentum | 30 min | 60 | -0.004 | -0.24 | 40.0% | 0.034 (20) |
| Price action | 15 min | 60 | -0.003 | -0.27 | 45.0% | 0.009 (20) |
| Price action | 30 min | 60 | -0.006 | -0.49 | 45.0% | 0.028 (20) |
| Volume | 15 min | 40 | 0.027 | 1.59 | 62.5% | 0.062 (20) |
| Volume | 30 min | 40 | 0.029 | 1.58 | 60.0% | 0.072 (20) |
| Volatility | 15 min | 60 | -0.004 | -0.29 | 48.3% | 0.011 (20) |
| Volatility | 30 min | 60 | 0.000 | 0.00 | 50.0% | 0.006 (20) |

By month, total score:

| Month | Horizon | Days | Mean IC |
|---|---|---|---|
| 2026-09 | 15 min | 16 | -0.010 |
| 2026-10 | 15 min | 20 | -0.034 |
| 2026-11 | 15 min | 19 | 0.068 |
| 2026-12 | 15 min | 5 | -0.070 |
| 2026-09 | 30 min | 16 | -0.030 |
| 2026-10 | 30 min | 20 | -0.019 |
| 2026-11 | 30 min | 19 | 0.085 |
| 2026-12 | 30 min | 5 | -0.067 |

Direction alone: of the ranked stocks, the share that moved the way the score said (95% interval):

- 15 min: 50.3% (49.7%–50.9%, n = 27039)
- 30 min: 51.1% (50.5%–51.6%, n = 27150)

## 2. Chop gate

Stocks with a direction, kept (efficiency ratio at or above the threshold) against dropped: mean signed forward return in daily ATRs, and the spread between them. Chosen on the first 40 sessions (largest spread, at least 5% of stocks on each side), checked on the last 20. In use: 0.3.

**15 minutes.** Chosen on the first part: 0.20. Spread on the last part: 0.006 at 0.3, 0.002 at the chosen threshold.

| Threshold | Kept | Dropped | Kept mean | Dropped mean | Spread | Kept size | Dropped size |
|---|---|---|---|---|---|---|---|
| 0.05 | 261,389 | 117,511 | 0.002 | 0.000 | 0.002 | 0.079 | 0.069 |
| 0.10 | 164,715 | 214,185 | 0.003 | 0.001 | 0.002 | 0.084 | 0.070 |
| 0.15 | 96,933 | 281,967 | 0.004 | 0.001 | 0.002 | 0.090 | 0.071 |
| 0.20 | 55,273 | 323,627 | 0.004 | 0.001 | 0.003 | 0.097 | 0.072 |
| 0.25 | 31,061 | 347,839 | 0.004 | 0.002 | 0.002 | 0.105 | 0.073 |
| 0.30 | 17,967 | 360,933 | 0.005 | 0.002 | 0.003 | 0.114 | 0.074 |
| 0.35 | 11,025 | 367,875 | 0.008 | 0.002 | 0.006 | 0.122 | 0.074 |
| 0.40 | 6,915 | 371,985 | 0.012 | 0.002 | 0.010 | 0.129 | 0.075 |
| 0.45 | 4,230 | 374,670 | 0.016 | 0.002 | 0.015 | 0.134 | 0.075 |
| 0.50 | 2,612 | 376,288 | 0.024 | 0.002 | 0.023 | 0.142 | 0.075 |
| 0.55 | 1,540 | 377,360 | 0.032 | 0.002 | 0.031 | 0.143 | 0.076 |
| 0.60 | 894 | 378,006 | 0.029 | 0.002 | 0.027 | 0.145 | 0.076 |

**30 minutes.** Chosen on the first part: 0.20. Spread on the last part: 0.012 at 0.3, 0.005 at the chosen threshold.

| Threshold | Kept | Dropped | Kept mean | Dropped mean | Spread | Kept size | Dropped size |
|---|---|---|---|---|---|---|---|
| 0.05 | 251,981 | 110,581 | 0.006 | 0.001 | 0.005 | 0.111 | 0.097 |
| 0.10 | 160,317 | 202,245 | 0.008 | 0.002 | 0.006 | 0.116 | 0.098 |
| 0.15 | 95,383 | 267,179 | 0.009 | 0.003 | 0.006 | 0.124 | 0.100 |
| 0.20 | 54,874 | 307,688 | 0.011 | 0.004 | 0.007 | 0.132 | 0.102 |
| 0.25 | 30,991 | 331,571 | 0.011 | 0.004 | 0.007 | 0.142 | 0.103 |
| 0.30 | 17,955 | 344,607 | 0.011 | 0.004 | 0.007 | 0.152 | 0.104 |
| 0.35 | 11,019 | 351,543 | 0.016 | 0.004 | 0.012 | 0.164 | 0.104 |
| 0.40 | 6,912 | 355,650 | 0.024 | 0.004 | 0.020 | 0.174 | 0.105 |
| 0.45 | 4,227 | 358,335 | 0.030 | 0.004 | 0.026 | 0.183 | 0.105 |
| 0.50 | 2,609 | 359,953 | 0.047 | 0.004 | 0.043 | 0.193 | 0.106 |
| 0.55 | 1,537 | 361,025 | 0.062 | 0.004 | 0.057 | 0.200 | 0.106 |
| 0.60 | 891 | 361,671 | 0.065 | 0.005 | 0.060 | 0.208 | 0.106 |

(Thresholds tried: 0.05 to 0.6; the tables are the first part. Size: the mean move either way, in daily ATRs.)

## 3. Event studies

Each race starts after the bar and asks whether price goes half a 1-minute ATR the expected way before it goes past the stop; a bar that does both counts as a miss. The baselines run the same race from a random zone of the same width that the same bar trades into (same time), and with the same distances from random bars of the same session (random time). Rates are among races that finished, with 95% intervals.

| | Events | Unresolved | Hit rate | Same time | Random time |
|---|---|---|---|---|---|
| Order block, first test (stop half an ATR past the far edge) | 301,050 | 768 | 69.5% (69.4%–69.7%, n = 300282) | 62.7% (62.7%–62.8%, n = 3004756) | 67.6% (67.5%–67.6%, n = 3006031) |
| Liquidity sweep (stop past the sweep's extreme) | 150,683 | 226 | 58.4% (58.2%–58.7%, n = 150457) | – | 57.4% (57.3%–57.4%, n = 1505664) |

Liquidity levels at the end of each session, by kind:

| Kind | Swept | Broken | Pending | Untouched |
|---|---|---|---|---|
| equal_highs | 64,903 | 31,619 | 855 | 17,014 |
| equal_lows | 73,657 | 32,519 | 671 | 14,713 |
| or_high | 5,075 | 2,645 | 4 | 5,356 |
| or_low | 5,523 | 2,466 | 11 | 5,080 |
| prev_high | 3,576 | 2,261 | 4 | 7,239 |
| prev_low | 4,152 | 2,387 | 11 | 6,530 |

## 4. What this does not measure

- Costs and slippage: these are price moves, not trades.
- The 5-second sampling of a live session: kept sessions hold the official minute candles, so the replay sees cleaner highs and lows than the live board did (gap D1).
- Overnight moves: every forward window ends inside its session.
- Anything the weights should become: that is a separate, documented decision (V2).
