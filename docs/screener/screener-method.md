# Screener method: every formula and constant

The minute Screener (Markets > Boards, Overview and Stock) ranks the
F&O stocks each minute of the session. This page states every definition it uses, as the code
implements it. Each formula is our own. The design and its reasons are in
`docs/screener/orderblock-analysis.md` section 2; the constants live once, in
`backend/src/engine/screener/params.py`.

**Analytics, not investment advice.** The score describes how strong and clean a stock's move has
been so far today. It does not predict prices, and nothing here places, changes or cancels an
order (`backend/tests/test_screener_import_closure.py`).

The Screener's Method page shows this document. The frontend is built without `docs/`, so after
editing it run `node scripts/export-screener-method.mjs` (a logic spec fails until you do).

**Never made up.** A value that cannot be computed is `null` with its reason, never `0` and never a
guess. With no broker connected, an expired token, or the market closed, the Screener says so in
words and computes nothing new.

## 1. Data

| Input | Where from | Code |
|---|---|---|
| Universe | Listed F&O **stocks** from Settings > F&O stocks (NSE's `fo_mktlots.csv`), with each stock's sector from NSE Indices (unclassified stays `null`). Indices are not screened. | `src/data/fo_universe.py`, `screener_minute.load_universe` |
| Futures for OI | Each stock's two nearest unexpired monthly futures, from the broker's instrument master | `get_futures_contracts` |
| Quotes (feed `polling`, the default) | One batch read of every stock and its two futures every **5 s** during a session, in calls of up to **500** instruments, through the shared broker rate limiter | `screener_minute.sweep`, `src/brokers/rate_limit.py` |
| Quotes (feed `streaming`, Zerodha only) | Kite's market-data WebSocket in `full` mode, subscribed to every stock and its two futures (Kite allows 3,000 instruments a connection). Each stock tick is one sample, timed when it arrived; a future's tick updates its OI, and the futures' quotes are still read once a **minute** for their OI (whether Kite's ticks carry a future's OI is unverified, O5); the near + next total uses each future's latest OI from either. Whenever the stream is not delivering (connecting, dropped, refused, or silent for over **10 s**), the 5-second poll runs instead, and the status line says why. | `src/brokers/kite_stream.py`, `kite_ticker.py`, `screener_minute.ensure_feed`, `on_ticks` |
| Minute bars | Built from the samples. **Open** = the minute's first sample, **close** = its last, **high/low** = the highest and lowest *sampled* price (polling: 12 samples a minute, so they can understate the true range; streaming: every tick Kite sends, whose frequency is not published and is measured by the live check below). **Volume** = the change in the broker's cumulative day volume across the minute (exact). | `src/engine/screener/bar_builder.py` |
| Official candles | The broker's 1-minute candles. They backfill the session when the Screener starts after the open, give the minute the sweeps started in (09:15 on a normal day, read back once it is over, as the bar builder never emits that minute), and replace the sampled bars after the close. In a session only finished minutes are taken. Where both exist for a minute, the official candle wins. | `bars_from_candles`, `merge_session` |
| Daily candles | The last 45 calendar days, for the daily ATR and the reference levels. A stock whose candles did not come is asked for again, up to twice, after the rest | `load_daily_baselines`, `retry_daily_baselines` |

No sample means no bar. A halted stock or a missed sweep leaves a gap, never a flat bar. The
minute the bar builder starts in is never emitted, because its open is unknown. A quote or tick
whose exchange timestamp is more than 2 minutes old is not taken as a new sample.

**How close the bars came (`bar_check`).** At every close, before the official candles replace the
sampled bars, the two are compared minute by minute and the result is kept in the session file
(`bar_check`, and in the day's final board) with the number of samples each feed gave: the share of
minutes whose high and
low were caught exactly (within half a paisa), and the mean and largest gap, as a percent of the
official close, by which the official high was above the sampled one or the official low below it.
A sampled extreme beyond the official one counts as not exact with a gap of zero. It measures the
feed; it changes no bar and no score. The **Feed quality** panel below this page lists it for the
last 25 kept sessions, with the same measures per feed weighted by the minutes compared. A session
downloaded from the official candles (backfilled) or rebuilt after a restart has nothing to compare
and says so.

## 2. Building blocks

Notation: one-minute bars `b_t = (O, H, L, C, V)`, `t = 0` at 09:15 IST.

- **True range** `TR_t = max(H_t − L_t, |H_t − C_{t−1}|, |L_t − C_{t−1}|)`.
- **ATR**: Wilder's (1978), period **14**. `ATR_14` = the mean of `TR_1 … TR_14`, then
  `ATR_t = (ATR_{t−1} × 13 + TR_t) / 14`. `null` for the first 14 bars. The same function gives
  `ATR_1m` (on today's minute bars) and `ATR_d` (on the completed daily bars, today excluded,
  needing at least 15). The backtest engine's `_compute_atr` is a simple rolling mean instead and
  is not used here.
- **VWAP** from 09:15 on the typical price: `Σ((H + L + C) / 3 × V) / ΣV`. `null` until volume
  trades.
- **Efficiency ratio** (Kaufman, 1995) over the session:
  `ER_t = |C_t − O_0| / (|C_0 − O_0| + Σ_{i=1..t} |C_i − C_{i−1}|)`. The first step is taken from
  the session's open, so ER stays within [0, 1]. ER is 0 when nothing moved.

## 3. Detectors (no look-ahead)

Every event carries the bar at which it became knowable. The result at bar `t` uses nothing after
`t` (tested by replaying truncated sessions).

| Detector | Definition | Constant |
|---|---|---|
| **Swing** | High at `i`: `H_i > max(H_{i−3..i−1})` and `H_i ≥ max(H_{i+1..i+3})` (low mirrored). Known at `i + 3`. | `SWING_K = 3` |
| **Trend** | From the last two known swing highs and lows: HH and HL → up, LH and LL → down, else range | — |
| **BOS / CHoCH** | A **close** beyond the latest known swing high (low) by `ε = 0.05 × ATR_1m`. With the trend it is a BOS, against it a CHoCH. Each swing breaks once. | `BREAK_EPSILON_ATR = 0.05` |
| **Order block** | Formed at a bullish break at bar `j` of the swing at `s`. Origin `m` = the lowest low in `(s, j]`, the latest bar on a tie. The block's candle = the last bearish candle in `m … m − 10`, else `m` itself. Needs displacement `C_j − L_m ≥ 1.0 × ATR_1m`. Zone = that candle's full range. Bearish blocks mirror this. | `OB_LOOKBACK_BARS = 10`, `OB_DISPLACEMENT_ATR = 1.0` |
| **Block lifecycle** | `fresh` → `tested` (the first bar after `j` that trades into the zone) → `mitigated` (a close beyond the far edge). The previous session's unmitigated blocks carry over as `prior_session`, with their lifecycle restarted on today's bars. | — |
| **FVG** | Bullish when `L_{i+1} > H_{i−1}`, known at `i + 1` (bearish mirrored). Only a flag on a block whose impulse contains one. | — |
| **Liquidity** | Equal highs (lows): known swings within `τ = 0.10 × ATR_1m` of each other. The level is their mean and the zone is `[min − τ/2, max + τ/2]`. Plus the previous session's high and low, and the opening range (bars 0–14). | `LIQUIDITY_TOLERANCE_ATR = 0.10`, `OPENING_RANGE_BARS = 15` |
| **Liquidity status** | `swept` = traded beyond by more than `τ/2` and closed back inside within 3 bars. `broken` = closed beyond and stayed beyond for 3 bars. `pending` = beyond, not yet settled. `untouched` otherwise. | `LIQUIDITY_CONFIRM_BARS = 3` |
| **Support / resistance** | Candidates: unmitigated block edges, liquidity levels, today's swings, the previous session's high, low and close, the previous calendar week's (Mon–Sun) high and low, and VWAP. Candidates within `τ` merge into their mean, keeping every reason. The **2** nearest below the last price are support and the **2** nearest above are resistance. | `LEVELS_PER_SIDE = 2` |

## 4. Score (0–100)

1. **Warm-up.** With fewer than **15** bars (before 09:30) the score is `null`, "warming up".
2. **Direction** `d`. `d = +1` when the latest structure event is bullish and `C_t > VWAP_t`, and
   `d = −1` when it is bearish and `C_t < VWAP_t`. Otherwise the score is `0`, "no clear direction".
3. **Chop gate.** `ER_t < 0.30` gives a score of `0`, "choppy".
4. **Components**, each in [0, 1] (`clip` to [0, 1]):

| Component | Formula | Missing when | Weight |
|---|---|---|---|
| OI | `ΔOI = (OI_t − OI_prev) / OI_prev` on near + next month futures OI combined. Rising: `clip(ΔOI / (2 × med20))`. Falling: `0.4 × clip(−ΔOI / (2 × med20))`. `med20` = the median absolute day-to-day change over the last 20 sessions. | Fewer than 20 stored sessions of closing OI, or either future's OI missing | 0.25 |
| Momentum | `clip(d × (C_t − VWAP_t) / ATR_d / 0.5)` | No daily ATR | 0.25 |
| Price action | `0.5 × [last event is in direction d] + 0.5 × clip(position)`, with position = `(C − L_day) / (H_day − L_day)` for `d = +1` and `(H_day − C) / (H_day − L_day)` for `d = −1` | The day has no range yet | 0.20 |
| Volume | `clip((RVOL − 1) / (2.0 − 1))`. RVOL = session volume to this minute ÷ the 20-session mean of cumulative volume to the same clock minute. | Fewer than 20 stored sessions | 0.15 |
| Volatility | A trapezoid on `R = (H_day − L_day) / ATR_d`: 0 at `R ≤ 0.5`, rising to 1 at `R = 1.0`, 1 up to `R = 2.0`, falling to 0 at `R ≥ 3.0` | No daily ATR | 0.15 |

5. **Combine.** `score = round(100 × Σ w·s / Σ w)` over the components that could be computed. A
   missing component is left out and named ("partial: no OI, no volume"). With fewer than **3**
   components the score is `null`, "insufficient data".

On a first day there is no stored history, so OI and volume are missing (named as such) and the
score uses momentum, price action and volatility. The OI and volume baselines come from the
Screener's own stored sessions: Zerodha's historical endpoint does not serve NFO futures here. Both
fill in after 20 sessions.

## 5. Boards, overview and sectors

- **Boards.** The bullish board has `d = +1` and score > 0, sorted by score. The bearish board
  mirrors it. **Top 20** each. Ties are broken by the higher OI component, then higher RVOL, then
  higher ER, then symbol A–Z. Each row shows its rank a minute earlier. Every other stock is listed
  with why it is off: warming up, no clear direction, choppy, insufficient data, score 0, below the
  top 20, stale quote, or no data yet.
- **Overview point.** `x = (C_t − C_prev) / ATR_d` (the day's move in daily ATRs), `y = d × score`.
  `null` coordinates stay `null`.
- **Breadth.** Advancers `C_t > C_prev`, decliners `C_t < C_prev`, and unchanged counted separately.
- **Sectors.** Per sector: the median `x`, the share of advancers and the mean `y`. A sector needs
  ≥ **3** members with data, else "n/a". Leading and lagging are the top and bottom `min(2, n // 2)`
  sectors by median. Unclassified stocks are in no sector.

## 6. Cadence and states

| When | What |
|---|---|
| Before the open, once a day | Read the stored sessions the day's baselines come from (on a worker thread, a file at a time), so the first sweep has only its price call to make |
| Every 5 s in a session | Sweep (quotes → bars), or with the feed `streaming` and the stream delivering, a check that it still is (the ticks build the bars as they arrive), and once a minute a read of the futures' quotes for OI |
| Minute close + 5 s | Analyse every stock (on a worker thread), rank, write the snapshot to Redis (`screener:latest`) and append it to `data_lake/screener/snapshots/YYYY/MM/DD.ndjson` |
| After the day's last session | Fetch the official candles, rebuild the **final** board from them (marked `final`), and keep the session (`data_lake/screener/sessions/YYYY-MM-DD.json`: bars, closing futures OI, open blocks and the day's baselines). Each sampled minute's bar keeps the futures OI (near + next) last read in it, so the session can be replayed with the OI the score saw (section 10). |
| The first sweep of a day, after the daily baselines | **History backfill.** For each of the last **21** trading days with no kept session, fetch every stock's official 1-minute cash candles from the broker and keep them as that day's session, marked `backfilled` (the volume baseline needs 20 sessions, the OI baseline 21). The closing futures OI (near + next month) is kept only for days after the last expiry, known by today's third month having traded that day: before it the then near month has expired and is no longer in the broker's list, so those days have no OI and nothing is put in its place. Read-only, at the broker's history rate (Kite 3 a second), never over a kept session; a broker with no history leaves the inputs missing. |
| Right after it | **Stocks new to the F&O list.** A stock with fewer than **20** kept sessions, once the store itself has that many, gets its own official 1-minute candles of the last **25** trading days, kept in `data_lake/screener/added_sessions/YYYY-MM-DD.json`: the session files are the record of what the Screener saw and are not written again. Its volume baseline and the orchestrator's odds read both. It had no future on those days, so its OI baseline fills in day by day. |
| A restart after the close | The next close-job firing finds the day's session not kept, loads that day's universe and baselines, takes one quote for the closing futures OI, and builds the same final board from the official candles. It is marked `recovered`, and is built once. It needs the switch on and a connected broker; a day with no session (a holiday) has nothing to recover. |
| 18:20 IST nightly | Delete snapshot files older than `screener_snapshot_keep_days` (default **90**, Settings > Screener). Session files are never deleted, and the nightly data-lake backup copies and checks them. |

- **Stale.** A stock whose newest bar is more than **2** minutes older than the market's is left
  off. On the final board, "the market's" means the universe's own last minute.
- **Partial data.** More than **20%** of the universe stale flags the whole board.
- **States** (`GET /api/v1/screener/status`):
  - `off`: switched off in Settings > Screener, `screener_minute`, default off;
  - `no_broker`: none connected, or never logged in;
  - `token_expired`: brokers end sessions each morning around 06:00 IST;
  - `closed`: outside every session; holidays have none, special sessions from Settings count;
  - `starting`, `preparing`, `running`, `idle` (no F&O list loaded).

## 7. Constants

| Name | Value | Meaning |
|---|---|---|
| `SWING_K` | 3 | Bars each side of a pivot; confirmation delay |
| `ATR_PERIOD` | 14 | Wilder ATR period, minute and daily |
| `BREAK_EPSILON_ATR` | 0.05 | Close beyond a swing, in `ATR_1m`, to count as a break |
| `OB_LOOKBACK_BARS` | 10 | How far before the origin to look for the opposing candle |
| `OB_DISPLACEMENT_ATR` | 1.0 | Minimum impulse, in `ATR_1m` |
| `LIQUIDITY_TOLERANCE_ATR` | 0.10 | `τ`, equal highs/lows and level merging |
| `LIQUIDITY_CONFIRM_BARS` | 3 | Bars to settle a sweep or a break |
| `OPENING_RANGE_BARS` | 15 | 09:15–09:29 |
| `LEVELS_PER_SIDE` | 2 | Support and resistance shown |
| `WARM_UP_BARS` | 15 | No score before 09:30 |
| `CHOP_ER_THRESHOLD` | 0.30 | ER below this scores 0 |
| `MIN_COMPONENTS` | 3 | Fewer gives `null` |
| `OI_FALLING_FACTOR` | 0.4 | Weight of covering / unwinding vs build-up |
| `MOMENTUM_FULL_ATR` | 0.5 | `ATR_d` beyond VWAP for a full momentum component |
| `RVOL_FULL` | 2.0 | RVOL for a full volume component |
| Regime | 0.5 / 1.0 / 2.0 / 3.0 | Trapezoid corners on `R` |
| `WEIGHTS` | 0.25 / 0.25 / 0.20 / 0.15 / 0.15 | OI / momentum / price action / volume / volatility |
| `BOARD_SIZE` | 20 | Rows per board |
| `SECTOR_MIN_MEMBERS` | 3 | Members with data for a sector figure |
| `SECTORS_SHOWN` | 2 | Leading and lagging, at most |
| `STALE_AFTER_MINUTES` | 2 | Stale cut-off |
| `PARTIAL_DATA_SHARE` | 0.20 | Share stale that flags the board |
| Sweep / batch | 5 s / 500 | Quote cadence and instruments per call |
| `screener_feed` | `polling` | Price feed, Settings > Screener; `streaming` reads Kite's WebSocket (Zerodha only) |
| `STREAM_QUIET_SECONDS` | 10 | A stream silent this long is treated as down and the poll takes over |
| `STREAM_RETRY_SECONDS` | 60 | Wait before trying again when the stream could not start |
| `OI_READ_SECONDS` | 60 | While streaming, how often the futures' quotes are read for OI |
| `PRICE_TOLERANCE` | 0.005 | Half a paisa: two prices this close are the same in `bar_check` |

All of these are starting priors, to be calibrated by the validation plan in
`docs/screener/orderblock-analysis.md` 2.12, not fitted values.

## 8. Hand-off to the strategy agents (optional)

Off unless the operating value `screener_handoff` is on (Settings > Screener). After the
day's **final** board, and only if it was built from full data:

- The top **N** of each board (`screener_handoff_top_n`, default 2, at most 5) are handed off. A
  row with a missing score input is skipped.
- Once per stock a day: a stock already handed off that day (by its audit row, which can't be
  edited, or by the strategy's name), or taken by the daily Screener (07:30) that day, is skipped.
- It needs an LLM provider (Settings > AI models). Without one nothing is handed off and the
  reason is logged, rather than give every stock the same placeholder strategy.
- Each one becomes a strategy objective for the same strategy pipeline the daily Screener uses. The
  objective states the board, rank, score and score inputs; the strategy is generated, validated
  and sandbox-tested like any other, created by `system:screener-handoff` and audited.
- The objective states the direction. A bullish setup asks for a long. A bearish one asks for a
  short with a known worst case, using only what paper trading can hold: a short in the stock's
  monthly future, a bought at-the-money put, or a bear call credit spread (the sold call hedged by
  a higher one bought). It never asks for a naked option or a short in the cash market. The
  instrument itself is chosen when the strategy is enrolled in paper trading.

Nothing more happens on its own. Paper trading needs the usual promotion and approval; live trading
needs the go-live gate, the approvals and the master switch; and every order still passes the
safety layer. The hand-off never places an order.

## 9. Alerts (optional)

Sent only to the notification channels that tick **Screener alerts** in Settings >
Alerts (the `scanner` alert level). A channel saved for the first time does not
get it. After each minute's board there are two kinds:

- **Entered the top N.** A stock ranked **N** or better on the bullish or bearish board that was
  not in that board's top N on the previous board (`screener_alert_top_n`, default 5).
- **Reached an order block.** A stock you watch (the Watch toggle on its Order Block chart) whose
  price came back into one of its blocks this minute (`fresh` → `tested`), or went through it
  (→ `mitigated`).

Rules, so a channel hears what is new and is not flooded:

- The first board of the day only primes: nothing is sent for what was already true at 09:16, or
  for a stock's blocks the first time it is seen (a stock just added to the watchlist). A restart
  primes again in the same way.
- Once per stock a day for each board's top N, and once for each block.
- At most `screener_alert_hourly_cap` alerts (default 12) in any 60 minutes; watched stocks'
  block alerts go first. The alert that reaches the cap says so, and the rest that hour are not
  sent (the boards still show them).
- A board built from partial data sends nothing, and the next full board is compared with the last
  full one.
- What was sent today and when is kept across a restart (in Redis), so a restart neither repeats
  an alert nor resets the cap.

Every alert says it is analytics, not investment advice, and that nothing was traded.

## 10. Validation

Whether any of this predicts anything is measured offline, never assumed. `backend/scripts/validate_screener.py`
replays kept sessions through the same `analyze` the live board runs, giving the score at each
minute only the bars up to that minute, and writes `docs/screener/screener-validation.md`, negative results
included. Nothing is scheduled and nothing changes on the board.

| Measure | Definition |
|---|---|
| Forward return | Close **15** and **30** minutes after the scored minute (the last bar at or before then) minus the scored close, in daily ATRs, signed by the score's direction. Inside the session only; none when the bars stop first. |
| Rank IC | Spearman correlation, across the stocks ranked at one minute (at least **10**), between the total score (or one component) and the signed forward return. A day's IC is the mean of its minutes'; reported as the mean over days with a t statistic over days, by month, and for the last third of the sessions alone. |
| Chop gate | Among stocks with a direction: mean signed forward return of those kept (efficiency ratio at or above the threshold) minus those dropped, for thresholds **0.05 to 0.60**. A threshold is chosen on the first two thirds of the sessions (largest spread, at least **5%** of stocks on each side) and checked on the last third. |
| Order block | From the close of the first test: does price go **0.5** 1-minute ATRs the block's way before trading **0.5** ATRs past its far edge? A bar doing both is a miss. |
| Sweep | From the close back inside: does price go **0.5** ATRs away from the level before trading beyond the sweep's extreme? |
| Baselines | The same race from a random zone of the same width the same bar trades into (order blocks), and with the same distances from random bars of the same session (both); **10** draws per event, seeded. Hit rates carry Wilson 95% intervals. |

A session kept by the live job is replayed with the baselines it used. A backfilled or downloaded
one is given baselines rebuilt the same way from the sessions before it, with daily candles
downloaded or, failing that, aggregated from its minute bars (labelled "derived": the official
close can differ slightly). The OI input is measured only on sessions whose bars carry the minute's
futures OI (kept from phase g4 on); elsewhere the score runs without it, as it does live.
Weights and thresholds were set before any of this data, so the ICs are out of sample for them;
changing them is a separate, documented decision.

**First run (2026-12-08; 60 downloaded sessions, 2026-09-08 to 2026-12-07, 218 stocks).** The
total score showed **no measurable ranking power**: mean IC 0.001 at 15 minutes (t 0.10) and 0.007
at 30 (t 0.47), with the sign changing from month to month; its direction was right 50.3% and 51.1%
of the time. No component was significant; volume came closest (IC about 0.03, t about 1.6, over
40 days). The OI input was not measured (no downloaded session carries minute OI). In the chop
gate, the follow-through spread grows with the threshold, and on the last 20 sessions 0.3 beat the
0.20 the first 40 chose (0.20 was the highest threshold the 5% rule allowed). First tests of an
order block reached their target 69.5% of the time, against 67.6% for the same race from a random
minute and 62.7% from a random zone at the same minute; sweeps 58.4% against 57.4%. These are price
moves before costs, and the intervals treat overlapping events as independent, so they are too
narrow. **Decision (V2):** the weights and the 0.3 gate stay as they are; nothing is fitted to a
result with no measurable signal. The run is repeated once about 40 live sessions with minute OI are
kept. The full report is `docs/screener/screener-validation.md`.
