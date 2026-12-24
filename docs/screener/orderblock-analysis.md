# Order-block and liquidity scanner: analysis and gap review (Stage 1)

Date: 2026-12-05. Branch: `feat/orderblock-scanner`. Status: Stage 1 (this analysis) approved by the
operator on 2026-12-05; Stage 2 under way, phase by phase (section 6). Decisions taken at approval
are in section 6.0.

What this document is: a clean-room design for an intraday order-block / liquidity scanner over the
NSE F&O underlyings, built only from public descriptions, open-source concepts and this
installation's own broker data; a map of what the app already has; the gaps; and a phased plan.

Every claim about this repository names a file and line (as of commit `27a1552`). Every outside
claim names a URL and the date it was read. Anything that could not be checked is marked
**unverified**.

---

## 0. Method and clean-room log

**Reference product.** order-block.com ("OrderBlock", operated by Options Oracle, Gujarat, India,
per its footer) is a commercial product. Its Terms forbid scraping or recording its rankings and
scores, automated access, reverse engineering, and building a competing product
(<https://order-block.com/terms>, section "What you must not do", read 2026-12-05). So:

- Only these public pages were read, each with one ordinary HTTP GET of its HTML, on 2026-12-05:
  `/` (home), `/updates`, `/about`, `/terms`, `/disclaimer`, `/disclosures`. Script, style, SVG and
  video content was discarded by the text extractor **unread**. No login, no network/API
  inspection, no video, image, JS or CSS analysis, nothing under `/login` or `/checkout`, no
  screenshots or recordings of the app.
- `docs/reference/orderblock/` was not opened (it does not exist in this checkout either, which
  was checked with `ls docs` only).
- No text, logo, imagery, layout or visual design is copied here. Features are described in our own
  words.
- **Their scoring.** The public `/disclosures` page describes how their ranking is computed. We
  note only that it exists. Our score (section 2.7) was designed separately from general market
  concepts, uses different inputs, a different reference price and a different chop rule, and is
  **not** an attempt to reproduce or approximate theirs. Stage 2 must not "tune towards" their
  board: we never see their rankings, and the validation plan (section 2.12) uses only our own
  data and forward returns.

**Network.** The session's default network blocked every host needed. A personal cloud
environment "TradingOS-2.0" was created (with your approval prompt) that adds read access to:
order-block.com, kite.trade, upstox.com, nseindia.com archives, niftyindices.com, github.com and
tradingview.com. `www.nseindia.com` itself still answers 403 to non-browser clients, and a call to
NSE's JSON holiday API was refused by the session's own safety policy (bot-protected API); NSE
data below therefore comes from the `nsearchives.nseindia.com` and `niftyindices.com` CSV files
only.

**Open-source code** was evaluated by reading PyPI metadata and the published wheels (downloaded
with `--no-deps --only-binary`, so no package code was run), and by running ruff, mypy `--strict`
and bandit over them in a scratch directory. Nothing was copied into this repository.

---

## 1. Public feature list of the reference product

Source: the six public pages listed above, read 2026-12-05. "Not known" means the public pages do
not say; nothing was inferred about internals.

| # | Category | What the public pages state (paraphrased) | URL |
|---|---|---|---|
| F1 | Order-block charts | Per-stock chart with marked order-block zones and liquidity levels; labels such as resistance, order block (a price range), support, liquidity on a sample card. Later: every zone of the day drawn where it formed, only the current setup labelled; popup charts with up to three further levels. | `/`, `/updates` (v2.8, v2.9) |
| F2 | Ranked boards | A Bullish board and a Bearish board ranking F&O stocks by one-directional intraday strength, strongest first; top 20 shown; choppy stocks are excluded (score zero). | `/`, `/about`, `/updates` (v1.0, v2.6) |
| F3 | Strength score | A per-stock strength score; the about page says it is normalised by the stock's normal daily move; the FAQ lists OI, momentum and strength as things it tracks. Formula published on `/disclosures` (deliberately not restated here, see section 0). | `/`, `/about`, `/disclosures` |
| F4 | Market overview | Every F&O stock as a dot at its move for the day, bullish above a line and bearish below, with counts; leading and lagging sectors named with their move. | `/updates` (v2.7) |
| F5 | Breadth bar | Count of F&O stocks up versus down, refreshed with the rankings. | `/updates` (v2.4) |
| F6 | Sector flow | Sectors ranked by the average strength of their F&O stocks, beside the boards. | `/updates` (v1.2) |
| F7 | Rank-change markers | Places moved since the previous minute; a highlight on entering the top ten. | `/updates` (v2.1) |
| F8 | Trading journal | Manual trade log (symbol, side, qty, entry, exit, note, from/to dates, setup tags), P&L calendar heatmap. | `/updates` (v1.4, v2.6), `/about` |
| F9 | Learning content | Short lessons (strength, order blocks, sizing, trade management), blog. | `/`, `/updates` (v2.2), `/about` |
| F10 | Community | Moderated members' forum. | `/updates` (v2.2) |
| F11 | Mobile and themes | Browser app on phone and desktop; light/dark themes. | `/`, `/updates` (v2.0, v2.5) |
| F12 | Holiday handling | Follows the trading calendar; on holidays shows the last session's closing board labelled as a holiday; special sessions such as Muhurat recognised. | `/updates` (v2.3) |
| F13 | Corporate actions | Prices adjusted for splits/bonuses before the daily-range normaliser. | `/updates` (v1.3) |
| F14 | Accounts and billing | Google sign-in, WhatsApp guest login, yearly plan, checkout, testimonials. | `/`, `/updates` (v2.5), `/terms` |
| F15 | Disclaimers | Analytics only, not investment advice; not SEBI-registered (IA/RA); derivatives risk statement citing SEBI studies. | `/disclaimer`, `/disclosures`, `/about` |

**Usage pattern (public).** Universe: "every F&O stock", "200+" (home page). Live on trading days
09:15–15:30 IST; rankings settle after the first few minutes; outside hours and on holidays the
last session's closing board is shown (home-page FAQ, `/updates` v2.3). Refresh: every minute;
"recalculated within seconds of each minute's close"; session backfilled when opened late
(`/updates` v1.1, v2.0, v2.5). Timeframe: 1-minute prices (`/disclosures`).

**Not known** (not stated publicly): how zones, order blocks, support/resistance or liquidity
levels are detected; any parameters; how OI and volume enter (if at all) beyond the FAQ wording;
sector taxonomy and source; data vendor; latency; how the chart is drawn; whether index
derivatives are included; history retention.

---

## 2. Clean-room specifications (our own definitions)

Design principles, taken from this codebase's rules: never fabricate data; a value that cannot be
computed is `null` with a reason, never `0`; no look-ahead (every derived event carries the bar at
which it became knowable); deterministic and fully unit-testable from offline fixtures; all
thresholds are named constants documented in `docs/screener/screener-method.md` (written in phase (c)) and
shown in the app.

**Notation.** One-minute bars `b_t = (O, H, L, C, V, OI)` for the session, `t = 0` at 09:15.
`C_prev` = previous session's close. `ATR_d` = Wilder's ATR(14) over the last 14 *completed*,
corporate-action-adjusted daily bars (Wilder, *New Concepts in Technical Trading Systems*, 1978).
*Corrected in phase (c):* this said the backtest engine already computes it; it does not.
`backend/src/engine/backtest/engine.py` `_compute_atr` is a simple rolling mean of the true range,
not Wilder's smoothing. The Screener has its own (`backend/src/engine/screener/bars.py`). `ATR_1m` =
Wilder's ATR(14) over the session's 1-minute bars (undefined for the first 14 bars).
`VWAP_t = Σ(typical price × V) / ΣV` from 09:15, typical price `(H+L+C)/3`.

### 2.1 Swing points (pivots)

- Bar `i` is a **swing high** when `H_i > max(H_{i-k} … H_{i-1})` and `H_i ≥ max(H_{i+1} … H_{i+k})`;
  swing low mirrored with `L` and `min`. Strict on the left, non-strict on the right: one point per
  flat top (the first bar of the plateau). Default `k = 3` on 1-minute bars.
- **Confirmation:** a swing at `i` becomes known at bar `i + k` and is emitted with
  `confirmed_at = i + k`. Consumers at time `t` see only swings with `confirmed_at ≤ t`.
- *Basis:* the fractal/pivot definition of Bill Williams (*Trading Chaos*, 1995) generalised to
  `k` bars, the same idea as `swing_highs_lows` in smartmoneyconcepts and `detect_swings` in pyvsmc
  (section 3). *Why `k = 3`:* a 3-minute confirmation delay is acceptable for a 1-minute board;
  `k = 5` is the documented alternative if the boards are too noisy. *Alternatives:* ATR-threshold
  ZigZag (no fixed delay but repaints its last leg; rejected for a live board).
- *Validation:* property tests on fixtures; the **no-look-ahead test** (run the detector on the
  series truncated at every `t`; its output must equal the full-series output filtered by
  `confirmed_at ≤ t`).

### 2.2 Market structure, BOS and CHoCH

- **Trend state** from the last two confirmed swing highs and lows: higher high and higher low →
  up; lower high and lower low → down; otherwise range (Dow-theory definition).
- **Break of structure (BOS):** a bar *closes* beyond the most recent confirmed swing high (bullish)
  or low (bearish) by at least `ε = 0.05 × ATR_1m`, in the direction of the trend state.
- **Change of character (CHoCH):** the first such close-based break against the prevailing trend.
- Each swing level can be broken once. Close-based (not wick-based) to avoid single-tick spikes;
  `close_break=True` is also the smartmoneyconcepts default.
- *Validation:* fixtures with hand-labelled breaks; no-look-ahead test as in 2.1.

### 2.3 Order block (OB)

- **Trigger:** a bullish BOS or CHoCH at bar `j` breaking the swing high at bar `s`.
- **Origin:** bar `m` = the bar with the lowest low in `(s, j]` (the start of the impulse that broke
  the level).
- **OB candle:** the last bearish candle (`C < O`) at or before `m` within 10 bars; if none, bar `m`
  itself. Bearish OB mirrored (last bullish candle before the impulse that broke a swing low).
- **Displacement requirement:** `C_j − L_m ≥ 1.0 × ATR_1m` (bullish); otherwise no OB is created.
  This keeps only blocks behind a real impulse.
- **Zone:** `[L_ob, H_ob]` of the OB candle (full range). `zone_mode = "body"` (open–close) is the
  documented alternative.
- **Lifecycle:** `fresh` → `tested` (first bar trading into the zone after `j`) → `mitigated`
  (a close beyond the far edge: below `L_ob` for bullish) or `expired` (session end). Unmitigated
  OBs of the previous session are carried as `prior_session` zones, flagged as such.
- *Basis:* the general "last opposing candle before an impulsive move that breaks structure"
  description used in public smart-money-concepts literature and in the pyvsmc docstring
  (`pyvsmc/order_blocks.py`, MIT). The origin/lookback/displacement rules are ours.
- *Validation (event study on our lake data):* for every OB's first test, does price move
  `0.5 × ATR_1m` in the OB direction before moving `0.5 × ATR_1m` beyond the far edge? Compare the
  hit rate with random zones of the same width placed at the same times (baseline). If OBs do no
  better than the baseline on 60 sessions, say so in the app and keep them as descriptive levels
  only.

### 2.4 Fair value gap (FVG) — supporting signal only

Bullish FVG at bar `i` when `L_{i+1} > H_{i-1}`, zone `[H_{i-1}, L_{i+1}]`, known at `i + 1`;
bearish mirrored. Used as a quality flag on an OB (impulse contains an FVG), not shown as its own
board. Same definition as smartmoneyconcepts `fvg()`.

### 2.5 Liquidity zones

- **Equal highs/lows:** two or more confirmed swing highs (buy-side liquidity) or swing lows
  (sell-side) within tolerance `τ = 0.10 × ATR_1m` of each other. Level = their mean; zone
  `[min − τ/2, max + τ/2]`.
- **Fixed references:** previous session high/low, today's opening range (09:15–09:29) high/low.
- **Swept:** price trades beyond the level by more than `τ/2` and closes back inside within 3 bars.
  **Broken:** closes beyond and stays beyond for 3 bars.
- *Why ATR-scaled tolerance:* smartmoneyconcepts' `liquidity()` uses a fixed `range_percent`
  (1% by default), which means very different things on a ₹100 and a ₹10,000 stock; ATR scaling
  treats them alike. *Validation:* sweep vs break frequencies; reversal rate after a sweep versus
  the baseline in 2.3.

### 2.6 Support and resistance

Candidate levels: unmitigated OB edges, liquidity levels (2.5), session swing highs/lows,
previous session high/low/close, previous week high/low, session VWAP. Levels within `τ` merge
(mean). **Support** = the two nearest levels below the last price; **resistance** = the two
nearest above. Each level carries its type(s), so the chart can say why it is there.
*Validation:* touch-and-hold statistics per level type on lake data.

### 2.7 Strength score (0–100)

The score answers one question: *how strong, clean and confirmed is this stock's intraday move in
one direction, right now?* It is analytics, not a forecast.

**Step 1 — direction `d`.** `d = +1` when the latest structure event (2.2) is bullish and
`C_t > VWAP_t`; `d = −1` when it is bearish and `C_t < VWAP_t`; otherwise `d = 0` and the score is
0 ("no clear direction").

**Step 2 — chop gate.** Kaufman's Efficiency Ratio over the session
`ER_t = |C_t − O_0| / Σ_{i=1..t} |C_i − C_{i−1}|` (Kaufman, *Smarter Trading*, 1995). If
`ER_t < 0.30` the stock is **choppy and scores 0**. *Alternative documented:* Choppiness Index
(E. W. Dreiss) over 14 bars ≥ 61.8. ER is chosen because it is bounded in [0, 1], needs no window
choice inside a session and is trivial to test. The 0.30 threshold is a starting prior to be
calibrated (2.12).

**Step 3 — five components, each mapped to [0, 1]** (`clip(x, 0, 1)`):

| Component | Raw measure | Map to [0, 1] | Weight |
|---|---|---|---|
| **OI** `s_O` | Futures OI change since the previous close, near + next month combined (so the monthly roll does not read as unwinding): `ΔOI% = (OI_t − OI_prev)/OI_prev`. | Rising OI with price in direction `d` (long or short build-up): `clip(ΔOI% / (2 × med20), 0, 1)` where `med20` = median of the stock's absolute daily `ΔOI%` over 20 sessions. Falling OI (short covering / long unwinding): `0.4 × clip(−ΔOI% / (2 × med20), 0, 1)`. | 0.25 |
| **Momentum** `s_M` | `d × (C_t − VWAP_t) / ATR_d` | `clip(raw / 0.5, 0, 1)` (half a daily ATR beyond VWAP = full) | 0.25 |
| **Price action** `s_P` | Structure + location | `0.5 × [last BOS/CHoCH in direction d]` + `0.5 × range position` where range position = `(C − L_day)/(H_day − L_day)` for `d = +1`, `(H_day − C)/(H_day − L_day)` for `d = −1` | 0.20 |
| **Volume** `s_V` | Time-of-day relative volume: session volume to minute `t` ÷ mean session volume to minute `t` over the last 20 sessions | `clip((RVOL − 1) / 1.0, 0, 1)` (2× normal = full) | 0.15 |
| **Volatility regime** `s_X` | Range expansion `R = (H_day − L_day) / ATR_d` | Trapezoid: 0 at `R ≤ 0.5`, rising to 1 at `R = 1.0`, 1 up to `R = 2.0`, falling to 0 at `R ≥ 3.0` (not yet moving vs. stretched) | 0.15 |

**Step 4 — combine.** `score = round(100 × Σ w·s / Σ w)` over the components that could be
computed. A component that cannot be computed (no futures OI, fewer than 20 sessions of minute
history, no ATR) is left out **and named** in the row ("partial: no OI"). With fewer than 3 of 5
components the score is `null` ("insufficient data"), not 0.

**Warm-up.** Before 09:30 (15 bars) every score is `null` ("warming up").

*Basis for each input:* OI/price build-up classification is standard public F&O teaching (e.g.
Zerodha Varsity, "Open Interest", linked from <https://kite.trade/docs/connect/v3/market-quotes/>);
VWAP as the intraday institutional reference and time-of-day relative volume are long-standing
public practice; ATR normalisation makes stocks of different volatility comparable; the
trapezoid penalises both inactivity and over-extension. *Assumptions:* weights are priors, not
fitted; the OI input uses futures only (option-chain OI is out of scope for v1).
*Alternatives:* percentile ranks of each raw measure across the universe each minute (always
spreads scores 0–100 even on a dead day — rejected, because a quiet market should show low
scores); a fitted logistic model (later, once 2.12 has data).

### 2.8 Ranking and tie-breaks

Bullish board: `d = +1`, score > 0, sorted by score descending; bearish board mirrored. Top 20
each. Ties broken by: (1) higher `s_O`, (2) higher RVOL, (3) higher ER, (4) symbol ascending — so
the order is fully deterministic. Each row also shows the rank one minute earlier (rank change)
and the reasons a stock is *off* the board when searched (choppy, no direction, warming up,
insufficient data, stale quote).

### 2.9 Market overview coordinates

One point per F&O stock: **x** = day move in ATR units `(C_t − C_prev)/ATR_d` (signed);
**y** = signed strength `d × score` (−100…100). Colour by sector, size by RVOL. Quadrants read
directly: strong up and confirmed (top right), up-but-unconfirmed (bottom right) and so on.
Breadth: count of `C_t > C_prev` vs `C_t < C_prev` (unchanged counted separately).
*Why not plain % change on the x-axis:* a 2% move means different things on different stocks;
ATR units make the cloud comparable.

### 2.10 Sector lead/lag

Per sector: median of `(C_t − C_prev)/ATR_d` over its F&O stocks, plus the share of advancers and
the mean signed strength. Needs ≥ 3 constituents with data, else "n/a". Leading = top 2 by median,
lagging = bottom 2. Median, not mean, so one outlier cannot carry a sector. Sector taxonomy: see
section 4.3.

### 2.11 Refresh cadence and session behaviour

- Compute once per minute, at minute close + 5 s (grace for late ticks), 09:16 to 15:30 IST.
- Market closed, weekend or holiday (per `nse_calendar`, section 4.2): serve the last session's
  final snapshot labelled "Market closed — last session <date>"; never a stale snapshot presented
  as live.
- No broker connected or token expired (~06:00 IST, `docs/CLAUDE.md` broker reminder entry): the
  board says so and shows nothing computed today.
- Stale data: a symbol whose newest bar is > 2 minutes old is excluded and counted; if > 20% of
  the universe is stale, the whole board is flagged "partial data".
- Snapshots persisted per minute (Parquet in the data lake, `scanner_snapshots/YYYY/MM/DD`),
  latest in Redis, so the closed-market board, the journal and validation can read them.
  *As built (phase (c)):* NDJSON, not Parquet, one line per minute in
  `data_lake/screener/snapshots/YYYY/MM/DD.ndjson`. A snapshot is a nested document appended once a
  minute, which NDJSON appends cheaply and Parquet does not.

### 2.12 Validation plan (own data only)

1. Gather 60 sessions of 1-minute candles for the universe (Zerodha: 55-day spans per call,
   `backend/src/brokers/zerodha.py:137`, 3 req/s ⇒ ~2–3 minutes for 218 symbols) and current
   futures with `oi=1`.
2. Replay the scanner minute by minute (same code path as live, clock injected).
3. Per component and for the total score: rank information coefficient against forward 15- and
   30-minute ATR-normalised returns (signed by `d`), by month, out of sample.
4. Chop gate: compare forward-return dispersion of gated-out vs kept stocks; tune 0.30 on the
   first 40 sessions, test on the last 20.
5. Detectors: the event studies in 2.3 and 2.5 vs baselines.
6. Publish the results in `docs/scanner-validation.md`, including negative results.
*Limit:* Kite's historical API gives minute OI only for live contracts; expired futures have only
day candles via `continuous=1` (<https://kite.trade/docs/connect/v3/historical/>), so the OI
component can be validated only over the windows of currently listed contracts (**unverified**
whether Upstox's expired-instruments API, a paid "Upstox Plus" feature per its rate-limit page,
fills this).

---

## 3. Open-source evaluation

Checked 2026-12-05. Lint fit measured against this repo's config (`backend/pyproject.toml:396-402`:
ruff `E,F,I,UP,B`, line length 100) with ruff `E,F,W,B,UP,S`, `mypy --strict`, bandit.

| Project | Licence (from the licence file) | Activity / maturity | Quality and fit | Decision |
|---|---|---|---|---|
| **smartmoneyconcepts** (`joshyattridge/smart-money-concepts`, PyPI) | MIT, "Copyright (c) 2020 NeuralNine" (wheel `licenses/LICENSE`; note the holder is not the PyPI author) | 0.0.27, 2026-04-03; 27 releases; PyPI status "1 - Planning"; no `python_requires`; ~2.3k stars (GitHub page via fetch agent, **unverified** by me) | One 987-line untyped module; `mypy --strict`: 20 errors incl. a real `datetime <= str` comparison (`smc.py:885`); ruff: 28 findings; bandit: none. Depends on **numba** (heavy LLVM wheel). Per-bar Python loops for OB/BOS. **Look-ahead:** `swing_highs_lows` uses a centred window (`shift(-(swing_length // 2))`, `smc.py:150-160`, after `swing_length *= 2`), so a swing appears at its pivot bar although it is only knowable `swing_length` bars later — a backtest leak if used naively. | **Re-implement our own.** Use as a concept reference (function list, `close_break`, `close_mitigation` ideas). No code copied. |
| **pyvsmc** (`Khaymat/pyvsmc`, PyPI) | MIT, "Copyright (c) 2026 vector_smc contributors" | 0.3.7, 2026-08-24; 10 releases, all in Aug 2026; status "4 - Beta"; Python ≥ 3.10 | Typed (`py.typed`), vectorised NumPy; `mypy --strict`: 23 errors in 7 files; ruff: 68 (mostly E501); bandit: 1 low (try/except/pass). Depends on numpy + **polars** (not numba, as the brief assumed). Docstring says the default tie rule changes in 0.4.0 (`swings.py:63-75`): API not stable. | **Re-implement our own.** Its documented plateau/tie semantics informed 2.1 (concept only). |
| **PKScreener** (`pkjmesra/PKScreener`) | MIT, "Copyright (c) 2023 pkjmesra (PKScreener)" (raw LICENSE, read by fetch agent) | Active: last commit 2026-08-16, ~12k commits, ~419 stars (fetch agent, **unverified** by me) | Large application, not a library; deps include `pyppeteer`, `bs4`, `requests_cache`, its own `PKNSETools`/`PKBrokers`; data acquisition method **unverified**. | **Skip** as code. Ideas only: F&O-only universe filter, "N-minute price and volume breakout" style scans. |
| **TradingView scripts** (MarketMaulers Order Blocks, NSE F&O Option Scanner, GISM Screener) | **Unverified**: tradingview.com script search and pages render with JavaScript; no licence header was readable without it. TradingView's House Rules say not to copy or use others' content without permission and credit (<https://www.tradingview.com/support/solutions/43000591638/>). | — | Pine Script; not portable. | **Skip.** Concept reference only, if at all; no code. |

Consequence: Stage 2 adds **no** third-party detector dependency. A `THIRD_PARTY_NOTICES` file is
still added (it records "none used" and the evaluation above) so that any later reuse has a home.

---

## 4. Current-state map

### 4.1 Frontend

| Area | Today | Evidence |
|---|---|---|
| Stack | Next 16.4.6, React 19.3, Tailwind 4, **recharts 3** only; no candlestick or financial-chart library | `package.json:16-31` |
| Tokens | Dark default palette with semantic tokens (`--primary`, `--destructive`, `--accent-nominal/caution/risk/neutral`) and five `data-palette` variants (nominal, caution, risk, neutral, light, contrast). **No bull/bear, demand/supply or liquidity tokens**; gains/losses are hard-coded hex in component classes (`.positive,.gain{#34d399}`, `.negative,.loss{#fb7185}`) | `app/globals.css:31-69`, `:340-372`, `:475` |
| Navigation | One list of nav targets per role (`navFor`); 13 pages; no scanner page | `lib/search-index.ts:20-36`, `components/shell/sidebar.tsx:51` |
| API client | All backend calls go through `lib/api.ts`; CI checks both ways (every client call has a route, every route is called or has a written reason) | `lib/api.ts`, `backend/tests/test_frontend_wiring.py:187-206` |
| WebSocket | `useWebSocketChannel(path, params, onMessage)` with one-time tickets and backoff | `lib/ws.ts:36-40` |
| Market Analysis | Ten tabs (Pulse, Technical Indicators, Freshness, Datalake, Holidays, Providers, Option Chain, Fundamentals, Macro, Broker Check); line charts via recharts | `app/(console)/analysis/page.tsx:49-59`, `:246-277` |
| E2E | ~60 Playwright specs, logic specs plus page specs against a real backend | `e2e/`, `e2e/README.md` |

### 4.2 Backend

| Area | Today | Evidence |
|---|---|---|
| Broker interface | `get_quotes` (batch), `get_historical_candles(symbol, "day"|"minute", start, end)`, option/futures contracts; `BrokerQuote` and `Candle` carry `open_interest` when the broker sends it | `backend/src/brokers/base.py:244-264`, `:370-385`, `:530-548` |
| Quote batching | `QUOTE_BATCH_SIZE = 100` (Kite allows 500 per `/quote`) | `base.py:232`, `zerodha.py:337-345` |
| Minute history | Zerodha: 55-day spans per call, `oi=1` requested; Upstox: one day per call, today from the intraday endpoint | `zerodha.py:137`, `:461-487`; `upstox.py:314-358` |
| Rate limiting toward brokers | **None found** at Stage 1: no shared limiter or token bucket in `src/brokers/` (searched for rate/throttle/sleep/Semaphore). Circuit breaker only. *Phase (c) added one:* a sliding-window limiter per broker and endpoint class on every read call | `backend/src/brokers/resilient.py`; now `backend/src/brokers/rate_limit.py` |
| Live prices | Polled quotes for subscribed symbols (~3 s), no broker WebSocket client | `backend/src/brokers/tick_source.py:83` |
| Intraday bars | Market-hours job every **300 s**, only for symbols with an active paper/live subscription | `backend/src/orchestration/market_data_scheduler.py:72`, `:88-101`, `:174-189` |
| Instrument master | Equities and indices **for subscribed symbols only**, `lot_size=1`; no F&O universe | `backend/src/data/broker_provider.py:234-253` |
| Sector mapping | **None.** `Instrument` has no sector column; the screener says so; market pulse sector indices come only from the synthetic provider; the broker provider raises "no real source" | `backend/src/models/instrument.py:18-45`, `backend/src/orchestration/screener.py:7-16`, `backend/src/data/providers.py:156`, `broker_provider.py:258-259` |
| Indicators | SMA, EMA, RSI, MACD, Bollinger; ATR only inside the backtest engine (a simple rolling mean of true range, **not** Wilder's, corrected in phase (c)); **no VWAP** at Stage 1 (the Screener's own Wilder ATR, VWAP and ER since phase (c)) | `backend/src/engine/indicators.py:23-59`, `backend/src/engine/backtest/engine.py:60`, `backend/src/engine/screener/bars.py` |
| Existing screener | Daily 07:30 IST, equities, volume + close-above-SMA filter, feeds passing names into the LLM strategy pipeline | `screener.py:61-176`, `screener_scheduler.py:22-23` |
| Market hours | Weekday + calendar + 09:15–15:30; **no special sessions** (Muhurat, Sunday budget session) | `backend/src/engine/paper_trading/market_hours.py:24-41` |
| Holiday calendar (G3) | Fixed-date holidays generated to 2040; movable dates from `config/nse_holidays.json` plus Settings > NSE holidays; `calendar_file_covers_year` drives an engine alert from 1 December | `backend/src/data/nse_calendar.py:44-56`, `:139-163`; `backend/src/data/nse_holiday_store.py`; `docs/gap-analysis-2026-10-30.md` "Status on 2026-12-04" |
| WebSockets | Channels incl. `/ticks` (Redis stream) | `backend/src/api/routes/websockets.py:122-291` |
| RBAC / audit | `register_policy` per route; CI sweeps every mutating route and every role; audit middleware on every 2xx mutation | `backend/src/api/routes/market_data.py:97-114`, `backend/tests/test_rbac.py:151`, `:185` |
| Notifications | Closed `AlertLevel` set mirrored in the frontend | `backend/src/notifications/types.py:16-31` |
| Safety layer | Single order choke point `create_order_intent` (kill switch → compliance → naked options → correlation); heartbeat isolation proven by an import-closure test in a fresh interpreter | `backend/src/orchestration/risk_gate.py:72`, `backend/tests/test_agents_heartbeat.py:8` |

**G3 status, checked against the brief.** The brief says the 2026 list is out of date. The repo
says otherwise: the eleven 2026 movable dates were checked against NSE's own holiday master on
2026-11-11 and match (`config/nse_holidays.json:2`, `docs/CLAUDE.md` 2026-11-11 entry). I could not
re-check NSE today (its site refuses this client). What *is* missing: (1) **2027** movable
holidays (NSE usually publishes in December; **unverified** whether out yet); (2) **special
sessions**: the calendar has no notion of a trading session on a weekend or holiday or with
non-standard hours (Muhurat trading on Diwali; reportedly a Sunday 1 Feb 2026 budget session —
**unverified**). See question 1.

### 4.3 Data we can get for the F&O universe

| Need | Source | Status |
|---|---|---|
| F&O underlyings | Source: NSE `fo_mktlots.csv` (<https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv>), the exchange's own list. Cross-check: the futures in Upstox's public instrument master (decided in phase (b); Kite's NFO dump, `zerodha.py:377`, needs a session token) | Fetched 2026-12-05: **218 stocks + 6 index underlyings** (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, NIFTYFPI), lot sizes per expiry month |
| Sector | NSE Indices' "Nifty Total Market" constituents CSV, column `Industry` (<https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv>; columns `Company Name, Industry, Symbol, Series, ISIN Code`) | Covers **all 218** F&O stocks (Nifty 500 list covers 217; UJJIVANSFB is the exception). 18 industry groups, e.g. Financial Services 55, Capital Goods 27, Healthcare 17. Kite's instrument CSV has **no sector field** (<https://kite.trade/docs/connect/v3/market-quotes/>). Weekly refresh with provenance; operator CSV upload as fallback. |
| 1-minute candles | Broker historical/intraday APIs (above) | Available; volume per bar; OI on futures |
| OI change | Futures quotes (`oi` in Kite `/quote`; Upstox full quote) and daily futures candles with OI for the previous close | Available for live contracts |
| Bulk quotes | Kite `/quote` 500 instruments, `/quote/ohlc` and `/quote/ltp` 1000; Upstox 500 keys per quote call | See 4.4 |

### 4.4 Broker rate limits and the scan budget

Sources, read 2026-12-05: Kite <https://kite.trade/docs/connect/v3/exceptions/> (quote 1 req/s,
historical 3 req/s, others 10 req/s), <https://kite.trade/docs/connect/v3/market-quotes/> (500 /
1000 / 1000 instruments per `/quote`, `/quote/ohlc`, `/quote/ltp`),
<https://kite.trade/docs/connect/v3/websocket/> (3,000 instruments per connection, 3 connections);
Upstox <https://upstox.com/developer/api-documentation/rate-limiting/> (standard APIs incl.
historical: 50/s, 500/min, 2,000/30 min; 500 keys per quote call; live feed 2 connections, 5,000
LTPC / 2,000 full keys).

Universe to watch: 218 stock spots + 6 indices + near- and next-month futures for OI (~448) ≈
**670 instruments**.

| Approach | Zerodha | Upstox | Verdict |
|---|---|---|---|
| Poll 1-minute candles per symbol each minute | 218 calls at 3 req/s = 73 s > 60 s | 218/min fits 500/min but 6,540 per 30 min ≫ 2,000 | **Infeasible** |
| Poll batch quotes every 5 s, build 1-minute bars locally | 2 calls/sweep (500 per call) = 0.4 req/s of the 1 req/s quote budget, shared with paper trading's polling | 2 calls/sweep = 720 per 30 min < 2,000 | **Feasible now** (bars are *sampled*: highs/lows from 12 samples a minute; volume from cumulative-volume deltas is exact; reconciled with official candles after the close) |
| Broker WebSocket, aggregate ticks to bars | 670 ≪ 3,000 per connection | 670 < 2,000 full keys | **Best**; needs a new streaming client (none exists) |
| Session backfill when opened late / after restart | 436 minute-candle calls ≈ 2.5 min at 3 req/s | 436 calls; uses ~22% of the 30-min budget | Feasible, once per start |
| Daily ATR/RVOL baselines | From the lake; top-up 218 day-candle calls once a day | same | Feasible pre-open |

Requirement that follows: a **per-broker async token-bucket limiter** shared by every caller
(paper trading, scanner, option chains), with the documented limits as configuration. *As built
(phase (c)):* a sliding-window log rather than a token bucket. A bucket refilled at the average
rate lets a burst through that a broker counting "per second" or "per 30 minutes" over a window
would refuse; the window log never exceeds the documented count in any window.

---

## 5. Gap table

Effort: S ≤ 1 day, M 2–4 days, L ≥ 1 week. Risk is delivery/correctness risk.

| # | Feature | Current state | Work needed | Effort | Risk | Decision |
|---|---|---|---|---|---|---|
| 1 | Bull/bear, demand/supply, liquidity colour tokens | None; hard-coded hex | Semantic tokens in all palettes with WCAG AA checks; refactor nothing else | S | Low | Build now (a) |
| 2 | Navigation for scanner pages | 13 pages, no scanner | One "Screener" nav entry with its own views: Liquidity Board, Order Block Chart, Market Overview, Method; mobile nav | S | Low | Done in (a) |
| 3 | 2027 holidays | Missing (operator task; alert from 1 Dec) | Enter via Settings when NSE publishes; test that the scanner honours it | S | Med (date not yet verifiable) | Build now (b) |
| 4 | Special sessions (Muhurat etc.) | No concept | `nse_special_sessions` table + Settings entry + `market_hours` support + tests | M | Med | Build now (b) |
| 5 | F&O universe | Subscribed symbols only | Universe sync from broker NFO dump, cross-checked with `fo_mktlots.csv`, with provenance and diff alerts | M | Low | Build now (b) |
| 6 | Sector mapping | None | `sector` per underlying from NSE Indices Total Market CSV, weekly, provenance, manual upload fallback | S–M | Low (source format may change) | Build now (b) |
| 7 | Shared broker rate limiter | None | Token bucket per broker/endpoint class, used by all callers | M | Med (touches paper-trading path; read-only calls) | Build now (c) |
| 8 | 1-minute bars for the universe | 300-s ingestion, subscribed only | Quote-sampling bar builder (5 s), session backfill, post-close reconcile | M–L | Med | Build now (c) |
| 9 | Broker WebSocket streaming | None | Kite/Upstox streaming clients → same bar builder | L | High | Later |
| 10 | Detectors (2.1–2.6) | None | Pure functions + no-look-ahead tests | M | Low | Build now (c) |
| 11 | Strength score, ranking (2.7–2.8) | None | Pure functions + fixtures + docs | M | Med (calibration) | Build now (c) |
| 12 | Snapshots, API, WS channel | None | Lake snapshots, Redis latest, `GET /scanner/*` read-only routes with RBAC policies, `/ws/scanner` | M | Low | Build now (c) |
| 13 | Liquidity Board page | None | Two ranked tables, rank change, reasons, honest empty states, disclaimer | M | Low | Build now (d) |
| 14 | Order Block chart | No candlestick chart | In-house SVG candlestick (or recharts custom shape) with zone/level overlays; no new dependency | M–L | Med | Build now (d) |
| 15 | Market Overview | None | Scatter (2.9), breadth bar, sector lead/lag (2.10) | M | Low | Build now (d) |
| 16 | Method page | None | In-app page explaining every formula, limit and data source | S | Low | Build now (d) |
| 17 | Validation harness (2.12) | None | Replay + IC + event studies, report doc | M | Med (results may be negative) | Build with (c), report after (d) |
| 18 | Trading journal | Orders/fills ledgers exist; no manual journal | Journal entries with tags, link to the board snapshot at entry, P&L calendar | M | Low | Done (e) |
| 19 | Scanner alerts | Notification fan-out exists | New `scanner` alert level (backend + Settings), dedupe and hourly cap | S–M | Low | Done (e) |
| 20 | Hand-off to strategy agents | Daily screener → LLM pipeline | Optional: top setups as objectives to the existing pipeline, paper only, import-closure test | M | Med | Done (f), off by default |
| 21 | Learning videos, blog | — | Out of scope; the Method page and docs cover the need | — | — | Skip |
| 22 | Community, testimonials, pricing, checkout, Google/WhatsApp login, device limits | — | Not meaningful for a self-hosted single-operator system | — | — | Skip |
| 23 | Light/dark switch | Palettes exist | New tokens defined for every palette; a switch is separate work | S | Low | Done (g7, 2026-12-12): System / Dark / Light, AA in both |

---

## 6. Phased roadmap

Every phase: re-read the code it touches; minimal diffs in existing patterns; RBAC policy on every
new route (read routes for all roles, mutations for operators) and audit on every mutation; tests
in the same phase; ruff, `mypy --strict`, bandit, `tsc`, existing pytest and Playwright green;
commit; report; wait for go-ahead. Nothing in any phase calls `create_order_intent`, a broker order
method or a risk-limit mutation, and phase (c) adds an import-closure test proving it.

### 6.0 Decisions taken at approval (2026-12-05)

- **The existing screener is upgraded in place, not run beside a new system.** The minute scanner
  designed here becomes the Screener: same name in the console (`/screener`), same scheduler module
  family in the backend (`backend/src/orchestration/screener.py`, `screener_scheduler.py`). Below,
  "scanner" in a file or route name from section 5 reads "screener" (for example
  `backend/src/engine/screener/`, `GET /api/v1/screener/board`, `/ws/screener`).
- Until phase (c) lands, the daily 07:30 IST job keeps running exactly as before (it is the only part
  of the screener that exists), and the Screener pages say so.
- Open for phase (c): whether the daily hand-off of up to three candidates to the strategy agents
  keeps its current filter (volume and close above the 20-day average, over the instruments already
  tracked) or takes the previous session's top setups from the upgraded screener (what phase (f)
  proposed). The operator decides before (c) starts.

### Phase (a) — design system and navigation shell (done)
- **Built:** tokens `--bull`, `--bear`, `--liquidity`, `--level-support`, `--level-resistance`,
  `--chop` (text and line colours) and `--zone-demand`, `--zone-supply` (faint fills) in the base
  palette and redefined in the light palette (the only palette that paints its own background),
  exposed to Tailwind as `text-bull` and so on; one "Screener" entry in the sidebar, the phone menu
  and the command palette; four views (Liquidity Board, Order Block Chart, Market Overview, Method)
  sharing one frame with the not-advice notice; each view shows an honest "not available yet" state
  and no data. No API call, no schema.
- **Files:** `app/globals.css`, `lib/contrast.ts`, `lib/screener-view.ts`, `lib/search-index.ts`,
  `components/shell/sidebar.tsx`, `components/shell/mobile-nav.tsx`,
  `components/screener/screener-frame.tsx`, `app/(console)/screener/**`.
- **Tests:** `e2e/screener-logic.spec.ts` (contrast arithmetic checked against a published pair;
  every token measured in every palette: 4.5:1 as text on the background and on cards, text over a
  zone fill, a zone's edge against its fill; the views; every role offered the page) and
  `e2e/screener.spec.ts` (every role reaches it from the sidebar; each view's heading, current-page
  marker, notice and empty state; on a 390 px phone the menu reaches it, the page does not scroll
  sideways and the view links are at least 44 px tall).
- **Acceptance:** contrast test green; no visual change to existing pages.
- **Rollback:** revert the commit; no data or schema.

### Phase (b) — calendar, F&O universe, sectors (done)
- **Built:**
  - *Holiday file found from anywhere.* `config/nse_holidays.json` was read relative to the
    working directory only, so a process started elsewhere (the e2e seed scripts run from
    `backend/`) found no file and treated every movable holiday as a trading day. In a local stack
    on 5 December 2026 that made the backend and the go-live seed script disagree about 24 November
    (Guru Nanak Jayanti), and two go-live specs failed. CI was not affected: it copies `config/`
    into `backend/config` first. A relative path is now also tried from `backend/` and the
    repository root (`nse_calendar.resolve_calendar_file`), so a local stack needs no such copy.
  - *Special sessions.* Table `nse_special_sessions(day, opens, closes, name, added_by)`; entered in
    Settings > NSE holidays by a SystemAdministrator (audited); refused in words when it has no
    name, ends before it starts, overlaps 09:15–15:30 on a trading day or another special session.
    Read by a new clock for the Screener, `backend/src/data/session_clock.py`.
  - *F&O universe and sectors.* Table `fo_underlyings` (symbol, kind, NSE's name, nearest lot size
    and its month, sector with its source and date, listed flag, first and last seen). Daily at
    08:20 IST and after startup (`fo_universe_fetch`, an operating value) it downloads NSE's
    `fo_mktlots.csv`; the sector file weekly, or sooner while a listed stock has none. A stock the
    sector file does not list is unclassified, never guessed; an underlying NSE stops listing is
    kept, marked unlisted. A file laid out differently is refused with the reason. Each run is a
    `market_data_provenance` row (pipelines `fo_universe`, `fo_sectors`). Settings > F&O universe
    shows the list, where each fact came from and when, and lets an administrator upload either
    file or refresh now (audited).
- **Departures from the plan, and why:**
  - *Special sessions do not open `is_market_open_ist`.* The live-order path, the paper desk and the
    schedulers read that clock; an entry in Settings must not open a window for orders (this work
    adds analytics only). The Screener reads `session_clock` instead, and
    `test_a_special_session_never_opens_the_trading_layer_clock` pins that the trading clock is
    unchanged. Whether the trading layer should ever honour special sessions is a separate decision.
    *Superseded in phase g10 (2026-12-12, the operator's decision, P5):* special sessions now open
    the trading clock too (paper and live), at their own hours only; see the g10 entry below.
  - *NSE's file is the source; a broker's list is the cross-check.* `fo_mktlots.csv` is the
    exchange's own publication and needs no broker login. The cross-check reads the futures in
    Upstox's public instrument master (no login, already downloaded by the Upstox adapter) when
    Upstox is connected; Kite's NFO dump needs a session token and is not used. A disagreement is
    an engine alert (`universe:fo:cross_check`); a failed download another (`universe:fo:fetch`).
  - *Trimmed fixtures.* The tests use trimmed copies of both files in their original layout
    (`backend/tests/fixtures/fo_universe/`), not the whole files. The parsers were run once on the
    whole files downloaded on 2026-12-05: 6 indices and 218 stocks, every stock with a lot size
    and a sector.
  - *2027 holidays.* Nothing to build: `test_an_added_holiday_closes_the_market_that_day_at_once_and_is_listed`
    already shows that a 2027 date entered in Settings closes the market. NSE had not published the
    2027 circular when this was written; the dates are the operator's to enter from it.
- **Files:** `backend/src/data/nse_calendar.py`, `session_clock.py`, `nse_special_session_store.py`,
  `fo_universe.py`, `backend/src/models/nse_special_session.py`, `fo_underlying.py`,
  `market_data_provenance.py`, migrations `b4e9c2d7a1f3`, `c7a3f1e8b2d5`,
  `backend/src/api/routes/operator_settings.py`, `market_data.py`, `fo_universe.py`,
  `backend/src/orchestration/fo_universe_job.py`, `market_data_scheduler.py`,
  `backend/src/brokers/upstox_instruments.py` (a read-only `futures_underlyings()`),
  `lib/api.ts`, `lib/fo-universe.ts`, `lib/holiday-settings.ts`, `components/settings/*`.
- **Tests:** `tests/test_nse_calendar.py` (the path, from both directories),
  `tests/test_nse_special_sessions.py` (the clock, the trading clock left alone, the routes, RBAC,
  audit, a restart), `tests/test_fo_universe.py` (both parsers on the real layout and on drifted
  ones, sectors or unclassified, unlisting, the refresh with its alerts and weekly sectors, the
  job's switch, the routes, RBAC, audit); migration parity, RBAC sweep and frontend wiring pass.
  Playwright: `e2e/operating-values.spec.ts` (special sessions added, refused on a trading day,
  removed; read-only for another role), `e2e/fo-universe.spec.ts` (both files uploaded through the
  page, the unclassified stock shown as such, a malformed file refused, read-only for another
  role), and logic specs for the form checks and the section's words.
- **Rollback:** both migrations are additive; `downgrade()` drops the tables and removes the two
  pipeline names (and their rows) from the provenance check. Nothing else reads the new tables yet.

### Phase (c) — scanner backend: limiter, bars, detectors, score (done)

Built as the Screener (6.0). Four commits on `feat/orderblock-scanner`:
`41aef2d` limiter, `6e431bc` detectors and score, `c8daaa2` bars and baselines, and this phase's
service, scheduler, API and WebSocket. Every formula and constant: `docs/screener/screener-method.md`.

- **Departures from the plan below, each deliberate:**
  - The limiter is a **sliding-window log**, not a token bucket (see 4.4). It covers GET calls
    only, so an order never waits behind a quote. Limits: Kite quote 1/s, historical 3/s, other
    10/s; Upstox 50/s, 500/min, 2,000/30 min. It is off in the test suite, which uses a fake clock.
  - **ER includes the first step** `|C_0 − O_0|`, so it stays within [0, 1] (2.7's formula could
    exceed 1 when the session's first bar moved against the day).
  - **Wilder's ATR is the Screener's own.** The analysis claimed the backtest engine already had
    it; that engine's ATR is a simple rolling mean (corrected in the notation, section 2).
  - **Snapshots are NDJSON**, not Parquet (2.11).
  - **The OI and relative-volume baselines come from the Screener's own stored sessions.** Each
    session's official minute bars and closing futures OI are kept after the close. Zerodha's
    historical endpoint here knows only NSE and index tokens, not NFO futures, so a 20-session OI
    history cannot be downloaded. Until 20 sessions are stored, OI and volume are missing **and
    named**, and the score uses momentum, price action and volatility (3 of 5, the minimum).
  - The switch is the operating value **`screener_minute`** (on/off, default off), not
    `SCANNER_ENABLED`.
  - Detectors live in `backend/src/engine/screener/`. The service is
    `backend/src/orchestration/screener_minute.py`, and its jobs are `screener_minute_scheduler.py`
    (the daily 07:30 job in `screener_scheduler.py` is unchanged). Routes are
    `GET /api/v1/screener/{status,board,overview,symbol/{symbol}}`, all roles, read-only, and the
    WebSocket is `/api/v1/ws/screener`.
  - Staleness on the **final** board is measured against the universe's own last minute, not
    15:30, so a session that ended early for everyone does not mark every stock stale.
  - The minute's analyses (about 4 ms a stock at a full session, about 0.9 s for 218 stocks) run
    on a worker thread so the API keeps answering. They read copies of the bars.
- **Tests (offline):** detectors and no-look-ahead (`test_screener_detectors.py`), score, ranking
  and overview (`test_screener_score.py`), bars and baselines (`test_screener_bar_builder.py`),
  limiter (`test_broker_rate_limit.py`), the service, gates, close and API
  (`test_screener_minute.py`), and isolation (`test_screener_import_closure.py`). Acceptance: a
  replayed fixture session (twelve quotes a minute, the real sweep and minute code) gives empty
  boards at 09:25 (warming up), then the uptrend top of the bullish board, the downtrend top of
  the bearish board, the chop off with its reason and the halted stock stale at 10:25. With no
  broker, an expired token or the switch off, the status says so and nothing is read or computed.
- **Not done here:** the pages (phase (d)); the broker WebSocket feed (quote polling is the
  feasible path today, 4.4); the daily hand-off decision (6.0) is unchanged by default.

*The plan as written before the phase:*

- **Scope:** per-broker token bucket (`backend/src/brokers/rate_limit.py`) wired into the
  adapters' read calls; quote-sampling bar builder (5 s sweep, raise Kite batch to the documented
  500 for this caller); session backfill; daily ATR/RVOL/OI baselines; pure detector package
  `backend/src/engine/scanner/` (`swings.py`, `structure.py`, `order_blocks.py`, `fvg.py`,
  `liquidity.py`, `levels.py`, `score.py`, `ranking.py`); scheduler `scanner_scheduler.py`
  (minute + 5 s, market-hours and calendar gated); snapshots to the lake and Redis; read-only
  routes `GET /api/v1/scanner/board`, `/scanner/symbol/{symbol}` (bars, zones, levels, score
  breakdown), `/scanner/overview`, `/scanner/status`; WS channel `/ws/scanner`.
- **Tests (offline only):** fixture minute sessions (trend up, trend down, chop, gap, halted/stale
  symbol, holiday, partial OI); each detector's hand-labelled cases; **no-look-ahead** test for
  every detector; score bounds, monotonicity in each component, chop gate → 0, missing component
  named, `<3` components → null; ranking determinism and tie-breaks; limiter never exceeds its
  rate under concurrent callers (fake clock); bar builder with sampled quotes and cumulative
  volume; **import-closure test** that `src.engine.scanner` and `scanner_scheduler` load no
  order-placement or risk-mutation module; RBAC and frontend-wiring tests updated.
- **Acceptance:** replay of a fixture session produces the expected boards at chosen minutes; with
  no broker the status route says "no broker connected" and nothing is computed.
- **Rollback:** scheduler behind `SCANNER_ENABLED` (default off until the operator turns it on in
  Settings > Operating values); removing it leaves the rest untouched.

### Phase (d) — Liquidity Board, Order Block chart, Market Overview (done)
- **Scope:** three pages using `lib/api.ts` + `useWebSocketChannel`: the two boards (rank, change,
  score with component bars, reasons, last-updated time); the chart page (candlesticks, OB boxes
  drawn from their formation time, liquidity lines, support/resistance with reasons, symbol search,
  next/previous stock); the overview (scatter, breadth, sector lead/lag); a Method page; empty
  states for no broker, market closed, holiday, warming up, stale and partial data.
- **Tests:** logic specs for pure view helpers (as `e2e/*-logic.spec.ts` do); page specs against
  the backend with a seeded fixture snapshot; 390 px viewport specs; contrast test reused.
- **Acceptance:** each page usable on a phone; every number traceable to the API; disclaimer on
  every page.
- **Rollback:** pages are additive; remove the nav entries.
- **Built (2026-12-06):** the four views replace the "not available yet" placeholders.
  - *Liquidity Board* (`app/(console)/screener/page.tsx`): the status line (state, session, the
    board's time, when the page last checked, whether `/ws/screener` is connected), the notices the
    state calls for, the bullish and bearish tables (rank, stock linked to its chart, score, rank
    change since the minute before, the five component bars with the missing ones named, last price,
    sector), and "Find a stock": any screened stock's rank or the reason it is on neither board,
    with the reasons counted.
  - *Order Block Chart* (`components/screener/order-block-chart.tsx`): the stock from `?symbol=`
    (read with `useSearchParams` inside `<Suspense>`), a symbol box with the board's stocks as
    suggestions, previous/next in board order; the score and its inputs; an in-house SVG of the
    minute candles with order-block zones, liquidity lines (dashed once swept or broken) and support
    and resistance; anything outside the bars' own price range listed in words instead of
    stretching the chart; and four tables (blocks, liquidity, levels with reasons, structure), which
    are also the chart's text alternative.
  - *Market Overview*: breadth, the scatter (move in daily ATRs across, signed strength up, dot size
    by relative volume; stocks with no move or no score counted as "not plotted", never put at 0),
    the ten furthest from the middle as links, and the sector table.
  - *Method*: `docs/screener/screener-method.md` itself. The frontend image is built without `docs/`, so
    `scripts/export-screener-method.mjs` copies it into `lib/screener-method.generated.json`, and a
    logic spec fails when the copy differs. `lib/markdown.ts` gained pipe tables for it.
  - Updates: each page fetches its REST response and fetches again when `/ws/screener` reports a new
    minute, the final board or a changed status, and once a minute as a fallback. The REST response
    stays the only thing shown, because only it says whether the board is live.
  - Empty states, all from the status and the board: switched off, no broker, broker session expired
    (with the 06:00 IST expiry), market closed or a holiday (the server's words) with the last final
    board labelled "not live", a board left over from an interrupted session, waiting for the first
    minute, warming up before 09:30, daily history still loading, stale quotes, partial data.
- **Departures:** a block's zone is drawn from its *candle* (where the zone is), falling back to the
  break that formed it, not from the formation time; a block carried from the previous session
  starts at the left edge. The scatter's dots are not links (two hundred tab stops); the list under
  it is. No chart library: `recharts` is already a dependency, but it has no candlestick or zone
  primitive, so the in-house SVG stayed (no new third-party code, so no `THIRD_PARTY_NOTICES` change).
- **Tests:** `e2e/screener-views-logic.spec.ts` (33 cases: notices per state, rank change, component
  bars, search, board order, formatting in IST, the WebSocket "is this news" rule, chart and scatter
  geometry, Markdown tables, the method copy). `e2e/screener.spec.ts` (12) against the real backend:
  `backend/scripts/seed_e2e_screener.py` runs the service's own `close_session` on six made-up stocks
  (`E2E…`, fixed formulas, test database only, `TRADINGOS_E2E_SEED=1`), so the final board is ranked
  by the real detectors and reported `live: false`; the spec removes it afterwards (its `--remove`
  deletes only files holding nothing but fixture stocks, `backend/tests/test_seed_e2e_screener.py`).
  The phone spec checks no view scrolls sideways at 390 px.

### Phase (e) — journal and alerts (done)
- **Scope:** `journal_entries` (operator-entered, audited) linked to the scanner snapshot of entry
  time; P&L calendar; `AlertLevel.SCANNER` (backend enum + Settings levels) for "entered top N",
  "price reached a watched OB", with per-symbol dedupe and an hourly cap; always worded as
  analytics.
- **Built:**
  - *Journal* (`backend/src/models/screener_journal.py`, `src/orchestration/screener_journal.py`,
    `src/api/routes/screener_journal.py`, migration `d2e6a9c4f1b8`, two new tables, nothing else
    changed). `GET/POST /api/v1/screener/journal`, `GET/PUT/DELETE /api/v1/screener/journal/{id}`:
    every role reads; System Administrator, Portfolio Manager and Risk Manager write; each change
    writes an audit row with what it was before. An entry is a stock in the F&O universe, long or
    short, quantity, entry time and price (times carry their offset; the page sends IST), an
    optional exit (time and price together, not before the entry, not in the future), up to ten
    tags and notes. The board link is a **copy** of where the stock stood on the newest snapshot of
    the entry's IST day at or before the entry time (`ScreenerStore.snapshot_at`): side, rank and
    score, or the reason it was on neither board, and whether that was the final board. With no
    such snapshot the link is empty and a note says why. It is worked out again only when the
    symbol or the entry time changes. P&L is `(exit - entry) x quantity` (signed for a short),
    **gross of charges**, which the journal does not ask for; an open trade has none. *(Charges and a
    net P&L since phase g5, P1.)*
  - *Page* `/screener/journal` (a fifth Screener view): the form (each problem named on its field),
    the month's P&L calendar by the IST day of the exit (a day with nothing closed is blank, a
    month with nothing closed has no total, never 0), and the entries with their board link, Edit
    and Remove (with a confirmation). Pure helpers: `lib/screener-journal.ts`.
  - *Watchlist* (`screener_watchlist`; `GET/POST /api/v1/screener/watchlist`,
    `DELETE /api/v1/screener/watchlist/{symbol}`, same roles, audited): a "Watch" toggle on the
    Order Block Chart.
  - *Scanner alerts* (`src/orchestration/screener_alerts.py`), after each minute's board in the
    minute job: a stock entering the bullish or bearish top N (`screener_alert_top_n`, default 5),
    and a watched stock's block going from fresh to tested or mitigated. The day's first board,
    and a stock's blocks the first time they are seen, only prime the memory; dedupe is per stock
    (once a day per board, once per block); an hourly cap in any 60 minutes
    (`screener_alert_hourly_cap`, default 12), watched stocks' blocks first, and the alert that
    reaches the cap says so; a board from partial data sends nothing and is not compared with.
    Every alert ends "Screener analytics, not investment advice. Nothing was traded." A failure
    there is logged and never stops the board. Both numbers are operating values.
  - *Settings:* the `scanner` level ("Screener alerts (analytics)") next to the others. A channel
    saved for the first time gets every level except this one (`DEFAULT_ALERT_LEVELS`): it is
    analytics, not something the system needs a person for, so it is ticked by hand.
- **Departures:** the memory of what was alerted is the process's own, so a restart primes again
  rather than re-alerting. The P&L is gross only. Rank and score of an entry come from the stored
  snapshot files; deleting those does not change entries already made.
- **Tests:** `backend/tests/test_screener_journal_api.py` (CRUD, RBAC for all four roles, audit rows
  with before and after, the refusals in words, the board link and the store's minute lookup,
  watchlist 409/404), `backend/tests/test_screener_alerts.py` (priming, dedupe, partial boards,
  watched blocks, the cap with a fake clock, the job surviving an alert failure), the `scanner`
  case in `test_outbound_alerts_wiring.py`, the journal, alerts and their routes added to
  `test_screener_import_closure.py`; `e2e/screener-journal-logic.spec.ts` (13: IST times, form
  checks, P&L words, board link words, the calendar); `e2e/screener.spec.ts` (+3: add, close,
  calendar and remove a trade through the page; the auditor reads only; watch and unwatch).
- **Rollback:** additive migration; disable the level (untick "Screener alerts" on each channel),
  or switch `screener_minute` off.

### Phase (f) — optional hand-off to strategy agents (done)
- **Scope:** an operator-enabled job that turns the top setups into objectives for the existing
  `run_strategy_pipeline` (the same path the daily screener uses, `screener.py:125-176`), paper
  only. Everything after that is gated exactly as today (approvals, go-live gate, master switch,
  safety layer).
- **Built** (`backend/src/orchestration/screener_handoff.py`, no new table, no new route):
  - Two operating values: `screener_handoff` (on/off, **off** by default) and
    `screener_handoff_top_n` (2, at most 5, per board).
  - The minute Screener's close job, after it publishes the day's final board, calls
    `run_handoff`. A board that is not final, or was built from partial data, hands off nothing.
  - The setups are the top N of each board, bullish first. A row with a missing score input is
    skipped (its rank rests on less than the full score).
  - Dedupe per stock per day, in the database: a strategy named `Screener hand-off: SYMBOL (day)`,
    or the daily Screener's `Screener candidate: SYMBOL (day)` (now `screener.candidate_name`),
    means the stock is skipped. A stock on both boards goes once.
  - Each setup calls `run_strategy_pipeline` with an objective that states the board, rank, score,
    score inputs and last price, says the board is analytics and not advice, and says the strategy
    is backtested, reviewed and approved like any other before paper trading. Created by
    `system:screener-handoff`; one audit row each (`screener_handoff.strategy_created`, with the
    board, rank, score, the board's time and the version's validation and sandbox results).
  - One stock's pipeline failure (an LLM outage) is logged, recorded as skipped and audited
    (`screener_handoff.failed`, with the strategy's id if the pipeline had already saved it); the
    rest go on.
    A failure of the whole hand-off is logged by the close job and never stops the final board.
  - The pipeline takes a strategy as far as it takes any: Ideation, Coding, then Backtesting once
    its code passes validation and the sandbox. The hand-off moves nothing further; paper needs
    the usual promotion and approval, live the go-live gate, approvals and master switch.
  - The daily 07:30 job is unchanged (open question 5 still stands).
- **Tests:** `tests/test_screener_handoff.py`: off by default; only a full final board; top N per
  board in rank order; missing inputs skipped; dedupe per symbol/day (again the same day, a stock
  on both boards, the daily Screener's strategy, the next day); one failure does not stop the rest;
  audited; the close job calls it and survives its failure. No live path: the module never names
  an order method, `promote_to_paper_trading`, `approve_strategy_for_live_eligibility`,
  `conditional_transition`, `ApprovalGate` or `StrategyStatus`; with every broker adapter's order
  methods replaced by ones that fail the test, a run leaves no order, trade, live intent, live or
  paper position, paper fill, subscription, daily signal or approval request, and no strategy past
  Backtesting. `tests/test_screener_import_closure.py`: the hand-off and the scheduler that calls
  it load none of the order and safety modules; through the strategy pipeline they load two pure
  gate evaluators (`go_live_gate`, `correlation_constraint`) and nothing else under
  `src.engine.risk`; the board, alerts, journal and routes still do not load the pipeline at all.
  Browser: the Method page's new section 8 and the two values in Settings.
- **Rollback:** switch off (`screener_handoff` to off). Strategies already made stay, like any
  other, and can be deprecated in Strategies.

### Phase g1 — reliability and data safety (done, 2026-12-06)

The first phase of `docs/screener/screener-gaps-plan-2026-12-06.md` (R1–R6):

- **R6:** `backend/tests/conftest.py` stops the run (`pytest_configure`, exit code 4) unless the
  database named in `DATABASE_URL` contains `test`, before any table is dropped.
- **R1:** `run_close` (`screener_minute.py`), given the database, recovers a close lost to a
  restart: when the last session has ended, today had sessions, and no session file exists,
  `recover_close` loads that day's universe and baselines, takes one quote batch for the closing
  futures OI and runs `close_session` from the official candles. The board and session file are
  marked `recovered`. The close job then runs the hand-off on it as usual.
- **R2:** `ScreenerStore.prune_snapshots`, run nightly at 18:20 IST by the minute scheduler, keeps
  `screener_snapshot_keep_days` (90) days of snapshot files; session files are never pruned. The
  data-lake backup (`src/data/backup.py`) copies and checks `screener/sessions/*.json` (row count:
  stocks with bars).
- **R3:** the alerter keeps what it sent today (dedupe keys and the hourly window) in Redis,
  `screener:alerts:YYYY-MM-DD`, two days. A restarted process reads it once a day, so it neither
  repeats an alert nor resets the cap. A Redis failure is logged; the process memory still works.
- **R4:** the hand-off dedupe first looks for a `screener_handoff.strategy_created` audit row for
  the stock and day, so renaming or deleting the strategy doesn't allow a repeat.
- **R5:** `configured_llm_providers()` (`llm_router.py`) lists the providers in the fallback
  order that have a key (or a URL, for local ones) and a model. With none, the hand-off creates
  nothing and logs why; the operating value's help says so.
- **Tests:** `test_conftest_database_guard.py`; recovery equals an uninterrupted run's board, once
  only, and not without a session, the switch, the close or a broker; pruning and the nightly job;
  the backup manifest; alerts after a restart and with Redis failing; a renamed or deleted
  hand-off strategy; no provider.
- **Rollback:** set `screener_snapshot_keep_days` high; the rest is additive.

### Phase g2 — hygiene, docs and the first-session runbook (done, 2026-12-06)

- **P3:** `docs/screener/screener-method.md` section 9 states the alert rules (the two kinds, priming, dedupe,
  the hourly cap, partial boards, the memory across a restart); the Method page copy is regenerated.
- **T1:** the browser fixture (`backend/scripts/seed_e2e_screener.py`) gains `E2EWAVE`, a slight
  rise under a wide wave: a direction, an efficiency ratio of about 0.06, so "choppy". It has no
  sector, so the sector figures are unchanged. `screener.spec.ts` checks the word in Find a stock.
- **T2:** coverage missed lines that ran because SQLAlchemy's async session runs on greenlets and
  coverage stopped tracing a coroutine after its first database await. `pyproject.toml` now sets
  `[tool.coverage.run] concurrency = ["greenlet", "thread"]`; `api/routes/screener.py` is 100%, with a
  new test for a listed stock with no bars yet.
- **T3:** already fixed by `9c63e20` (2026-12-05); the archive and scheduler tests pass here, where
  `chattr +a` works, with none skipped.
- **T4:** the top bar fits 360–390 px phones: tighter padding and gaps below `sm`, every control kept
  (each at least 30 px wide). The account button is now named by the user's name on a phone too,
  where its text is hidden. Spec: `engine-alerts.spec.ts`, "on a phone".
- **T5:** `scripts/e2e-stack.sh up|down|status` starts the browser stack as CI does (migrate, seed,
  every variable). Its encrypted stores live in `backend/secrets/e2e/` with a fresh key; `down` deletes
  only that folder. It refuses a database not on this machine. In `e2e/README.md`.
- **O2:** `docs/runbooks/screener-first-session.md`, run against the local stack where no broker is
  needed. Found on the way: before 09:15 the status says "Market closed" even without a broker (the
  runbook says so), and Settings' channel setup said a first save turns on "every alert level";
  since phase (e) it is every level but Screener alerts, and the text now says so.
- **D4:** not built; it needs NSE downloads, decision O4.

### Phase g3 — complete inputs from day one (done, 2026-12-06)

- **D2, the backfill** (`MinuteScreener.backfill_history`, run after the daily baselines by
  `prepare_history`): for each of the last 21 trading days (NSE calendar) with no session file, the
  official 1-minute cash candles of every stock, five days a call per stock, kept as a session file
  marked `backfilled`; then the day's volume and OI baselines are worked out again. 21, not 20: the
  OI baseline's median needs 20 day-to-day changes. A day with no candles is not written; a stored
  session is never overwritten; if every history call of a group fails (no historical-data access)
  it stops and tries again on the next prepared day.
- **The OI half** is near + next month at each day's close, as `futures_oi` adds them live, from the
  broker's daily futures candles. It is exact only for days after the last expiry: before it the then
  near month has expired, and expired contracts are not in the broker's instrument list (O5). Those
  days are told apart without a calendar rule: NSE lists the third month the day after an expiry, so
  a day on which today's third month has a candle is after the last expiry (a far month with no
  trade that day only makes the backfill keep fewer days, never a wrong one). Days before it have no
  OI, and the baseline fills in as sessions are kept.
- **Kite futures history:** the Kite adapter resolves `futures_symbol(...)` names to their NFO
  instrument tokens for the historical-data endpoint (Upstox already did), read-only, through the
  shared limiter.
- **D3:** the F&O universe is cross-checked against Upstox's file when Upstox is connected (as
  before), otherwise against Kite's NFO dump while a Kite session is valid; the result names which
  (`Kite NFO instrument dump`).
- **Tests:** `tests/test_screener_backfill.py`: the missing days written and marked, a stored one
  untouched, a second run makes no broker call; OI only after the last expiry and equal to near +
  next; with a mocked broker the first prepared day scores on 5 of 5 inputs; no history leaves the
  inputs missing and stops the backfill; through the real Kite adapter, a future's history asked for
  by its NFO token and the whole backfill within 3 history calls a second (fake clock).
  `tests/test_fo_universe.py`: the Kite cross-check is used and named, only with a valid session.

### Phase g4 — the validation harness (code done, 2026-12-06; first run and V2, 2026-12-08)

- **The first run (2026-12-08):** on the operator's Docker stack, `validate_screener download
  --sessions 60` (Zerodha, read-only, about 21 minutes) and then `replay` over that store; the
  report is copied unchanged into `docs/screener/screener-validation.md`. 60 sessions (2026-09-08 to
  2026-12-07), 218 stocks, 917,289 stock-minutes, 27,421 of them ranked. Total score: mean IC 0.001
  (15 min, t 0.10) and 0.007 (30 min, t 0.47), the sign changing by month; direction right 50.3%
  and 51.1%. No component significant (volume closest, IC about 0.03, t about 1.6, 40 days); OI not
  measured. Chop gate: the spread grows with the threshold; the first 40 sessions chose 0.20 (0.3
  keeps 4.7%, under the 5% rule), and on the last 20 0.3 did better (0.006 against 0.002 at 15
  minutes, 0.012 against 0.005 at 30). Order blocks, first test: 69.5% against 67.6% (random
  minute) and 62.7% (random zone, same minute); sweeps 58.4% against 57.4%. Caveats: no costs; the
  event intervals assume independent events; the universe is today's F&O list applied to every
  past session (survivorship).
- **V2, decided 2026-12-08 by the operator:** keep the weights and the 0.3 gate; fit nothing to a
  result with no measurable signal. Repeat the run once about 40 live sessions with minute OI are
  kept. Recorded on the method page, section 10.

- **V1, the measurements** (`src/engine/screener/validation.py`, pure): forward returns at 15 and
  30 minutes in daily ATRs, signed by the score's direction; per-minute Spearman rank IC for the
  total score and each component, averaged per day, t over days, by month and for the last third;
  the direction's hit rate; the chop gate's follow-through spread for thresholds 0.05 to 0.60,
  chosen on the first two thirds and checked on the rest; the event studies of 2.3 (first test of
  an order block) and 2.5 (reversal after a sweep) as races to half a 1-minute ATR, against a
  random zone of the same width at the same bar and the same distances from random bars (seeded),
  with Wilson intervals. The method page has them as section 10.
- **The replay** (`src/orchestration/screener_validation.py`, run by
  `backend/scripts/validate_screener.py replay`): every stock and session of a store through
  `analyze`, the function the live board calls, with the bars up to each scored minute (every 5th
  by default; `--workers` processes give the same result). A session the live job kept is given
  the baselines it used; others get baselines rebuilt the live way (volume curve and closing OI
  from the sessions before, the blocks the replay carried over, daily candles downloaded or
  derived from the minute bars, labelled). It writes `docs/screener/screener-validation.md` (the 2.12 plan
  called it `scanner-validation.md`), which says what it could not measure; with no sessions it
  says "Not run yet", which is what is in the repository now.
- **The download** (`validate_screener download --sessions 60`): the g3 backfill with a session
  count and lookback (defaults unchanged for the live job), into its own store
  (`data_lake/screener-validation`, never the live one), plus each stock's daily candles.
  Read-only, through the rate limiter: about 15 calls a stock, some 20 minutes at Kite's rate.
- **Minute OI kept live:** each sampled bar now carries the futures OI (near + next) last read in
  its minute, and the official cash candle that replaces it after the close keeps that OI. Kept
  sessions can then be replayed with the OI the score saw; downloaded sessions cannot (expired
  contracts, O5), so the OI input is measured once about 21 live sessions are kept.
- **Tests:** `tests/test_screener_validation.py`: a planted signal gives a positive IC and noise
  about zero (pure, and through the replay with returns dealt to other stocks); the score at a
  minute is unchanged when later bars change; the same seed gives the same result in one process
  or two; kept, downloaded, derived and missing baselines; minute OI replayed only where kept; the
  report's sections and its "not measured" notes; the download into its own store; the script.
  The import-closure tests cover the harness like the board.

### Phase g5 — product decisions (P1 journal charges, P2 bearish hand-offs; 2026-12-08)

Decided by the operator on 2026-12-08: charges both estimated and entered by hand (P1); bearish
setups hand off as short futures or defined-risk put spreads (P2).

- **P1, charges in the journal.** An entry now says what was traded (`instrument`: the cash
  market, futures, or options, whose prices are the premium; every earlier entry is the cash
  market) and can carry the charges from the contract note (`actual_charges`, 0 or more). Migration
  `a9d4c2f7e1b3`, additive: two columns with checks. For a closed trade the charges are estimated
  with the app's Indian cost model (`src/engine/backtest/friction.py`, with the paper engine's
  `PAPER_FRICTION_OVERRIDES`, now read through one helper, `friction_model_with`): both legs, every
  line (brokerage, STT, exchange charges with the IPFT, SEBI fee, stamp duty, GST), the cash market
  as intraday when the trade was entered and exited on the same IST day and delivery otherwise, a
  long buying first and a short selling first. Entered charges replace the estimate; the estimate is
  still shown beside them. The net P&L is the gross less the charges in use. No estimate, and a note
  saying why, where the cash market does not apply: a short held overnight (not allowed in the cash
  market) or an index (which has no cash market; a new entry on an index must be futures or
  options). Such a trade has no net until actual charges are entered. An open trade has neither.
  The API gives `charges_estimate` (basis, each line, total), `charges_estimate_note`, `charges`,
  `charges_source` (actual or estimated) and `net_pnl`; the audit log keeps the instrument and the
  actual charges before and after.
  - *Page:* the form has Instrument (the price fields read "premium" for options) and Actual
    charges; the entries show the instrument, the gross, the charges in words ("₹4.35 estimated
    (cash, intraday)", "₹5.00 from the contract note", or why there is none) and the net. The
    calendar shows each day's net under its gross, and the month's, only where every closed trade
    has charges to take off: a trade with none is never counted at its gross in a net.
  - *Tests:* `tests/test_screener_journal_charges.py` (every line checked by hand for intraday,
    delivery, a short, futures and options; the configured rates; actual against estimated) and
    the API cases in `tests/test_screener_journal_api.py`; the logic spec and the Screener page spec
    (an estimate of ₹4.35 on the fixture trade, then ₹5.00 entered).
- **P2, direction-aware hand-offs.** The objective (`objective_for`) now ends with a direction
  sentence (`direction_text`) before its approval line. Bullish: "Direction: long", flat
  otherwise. Bearish: "Direction: short", flat or short and never long-only, using one of
  `BEARISH_CONSTRUCTS`, which are the short-side positions the paper engine already opens on a
  SELL signal:
  - a short in the monthly future (`decide_order` on a `future` subscription);
  - a bought at-the-money put (`long_option`);
  - a bear call credit spread (`vertical_spread`: sell the at-the-money call, buy the call `width`
    strikes higher).

  The objective also rules out naked options and a short in the cash market. Nothing else changed:
  one strategy per setup, the same pipeline, the same stop at Backtesting, and every safety gate
  as before.
  - *Two departures from the plan's wording, both open questions in the g5 report:*
    1. *A bear call spread, not a bear put spread.* A bear put (debit) spread sells the lower put,
       and `naked_options_scan` requires each sold option to have a bought one further out of the
       money, so it blocks the spread. The paper engine's own bearish spread is the call credit
       spread for that reason.
    2. *The instrument class stays `equity`.* The pipeline's `options` class grounds fixed legs
       (`_default_option_legs`: NIFTY 20100/20300 calls, expiry 2026-09-25) against
       `mock_option_chain`. A stock's bearish hand-off would get invented NIFTY legs with invented
       prices marked "grounded". As for any strategy, the instrument is picked when it is enrolled
       in paper trading (`instrument_kind` future or option). Giving hand-offs the `options` class
       honestly would mean grounding real legs for the stock from the broker's instrument master
       first (`src/engine/options_grounding.py`, which is mutation-gated). *Resolved in phase g10:*
       with a broker connected, a bearish hand-off now has real legs (see the g10 entry below).
  - *Tests (`tests/test_screener_handoff.py`):*
    - Both objectives state their direction, and a bearish one names every construct.
    - Each construct is built through the engine's own functions on test contracts. A SELL signal
      opens a 750-unit short in a futures subscription and nothing in an equity one. `long_option`
      buys the 800 put. `vertical_spread` buys the 820 call and sells the 800 call. Both option
      plans pass the naked scan, and a bear put spread fails it.
    - The hand-off's strategies keep the `equity` class.
    - The no-live-path test now covers the pipeline's options path: run with the `options` class
      and a bearish objective, it records legs and reaches no order, subscription, signal or
      approval, and the strategy stops at Backtesting at the latest.


### Phase g6 — streaming bars (D1; code done 2026-12-08, the live check open)

Started on the operator's word ("start g6") before g4 could answer whether sampling error matters:
the g4 sessions were downloaded official candles, which have no 5-second sampling to measure. So
the phase also adds that measurement to every close (`bar_check`, below), for both feeds.

- **Codec** (`src/brokers/kite_ticker.py`, pure). Kite's binary frames as Zerodha publishes them
  (kite.trade WebSocket docs and Zerodha's MIT-licensed `pykiteconnect` `ticker.py`, both read
  2026-12-08): big-endian, a packet count then length-prefixed packets; ltp (8 bytes), quote (44),
  full (184, with five levels of depth each side) and the two index sizes (28, 32); prices in paise
  except currencies (÷10⁷) and segments 6 and 12 (÷10⁴); a heartbeat is a message under 2 bytes.
  An unknown packet size is skipped and counted, a frame whose lengths do not add up is refused
  whole. JSON text messages are read for errors; order postbacks are dropped unread. An encoder
  (the same layout) builds the test frames.
- **Client** (`src/brokers/kite_stream.py`). One connection to `wss://ws.kite.trade`, subscribe then
  `full` mode for at most 3,000 tokens; pings every 2.5 s and drops after 5 s without a pong (the
  same as `pykiteconnect`); reconnects after 1, 2, 4 … 60 s, back to 1 s once data came; a handshake
  refused with 401 or 403 stops it as `refused` (retrying cannot fix an expired token). The token is
  in the URL, as Kite requires: errors are logged with both credentials masked, and the websockets
  library's logger is kept above debug, where it prints the request line. It imports no adapter, so
  it has no order method (import-closure tests). An optional frame hook gives a recorder each
  message's bytes.
- **The Screener** (`src/orchestration/screener_minute.py`). `screener_feed` (Settings > Operating
  values, `polling` by default) picks the feed. With `streaming`, a Zerodha broker and a day under
  way, `ensure_feed` opens a stream for every stock and its two futures (tokens from the adapter's
  instrument master, `stream_tokens`) and keeps it for the day, opening a new one for a new day or
  a new login. A stock's tick is one sample for the same bar builder the poll feeds, timed when it
  arrived; a future's tick updates the near + next month OI. While the stream is healthy (streaming,
  and a tick within 10 s) the sweep skips the poll, but the futures' quotes are still read once a
  minute for their OI alone (`read_futures_oi`, `OI_READ_SECONDS`; the operator's decision of
  2026-12-08, so the OI input survives whatever O5's answer is). Each future keeps its latest OI
  from whichever source spoke last (a polled quote, a tick, the minute's read), so a change of feed
  carries it over; a failed read is logged and tried again a minute later. Otherwise the poll runs
  as before and the status
  says why in words (`feed`, `feed_detail`, `last_tick_at`; the board shows "Prices: …" and an info
  notice). Upstox, no tokens, or a stream that could not start: polling, with the reason; a failed
  start is retried after a minute. The stream is closed when the Screener stops for any reason and
  before the close job runs.
- **`bar_check`** (`agreement` in `src/engine/screener/bar_builder.py`). At each close, before the
  official candles replace the sampled bars, the two are compared per minute: the share of highs and
  lows caught exactly (within half a paisa) and the mean and largest gap, in percent of the official
  close. It is logged and kept with the sample count of each feed: in g6 only in the day's final
  board (the snapshot file, pruned after 90 days), since phase g7 in the session file too, which is
  never pruned and is backed up nightly. It changes no bar and no score; it is the evidence D1
  asked for, from every session from now on.
- **The live check** (`scripts/record_kite_stream.py`, logic in `src/data/kite_stream_recording.py`).
  Records the stream for chosen stocks and their futures to a JSON-lines file (each message's
  arrival time and bytes; never a credential), then reports tick gaps per instrument, whether the
  futures' ticks carried OI (O5), and, with the official candles fetched after the close and kept
  beside it, the `bar_check` measures for the recording. Replay builds bars the way the Screener
  does, and a test holds the two to the same bars from the same frames. Runbook:
  `docs/runbooks/screener-first-session.md`, section 6.
- **Tests:** `tests/test_kite_ticker.py` (layout, divisors, heartbeats, malformed frames),
  `tests/test_kite_stream.py` (against a real local WebSocket server: subscribe in full mode,
  reconnect and resubscribe, refusal, masking, the frame hook), `tests/test_screener_feed.py`
  (polling by default, fallback in every not-delivering state, a new day or login, Upstox,
  identical bars from ticks and polls, a spike only the stream sees, OI from futures ticks, stale
  ticks, the close's `bar_check`, the minute's futures OI read and its failure),
  `tests/test_kite_stream_recording.py`, the import-closure tests,
  and `tests/test_kite_stream_recorded.py`, which replays real recordings once one is committed
  and is skipped, saying so, until then.
- **Not verified (needs one recorded session, Zerodha connected):** how often Kite sends a tick
  (every trade or snapshots); whether full-mode futures ticks carry OI (O5); whether a stale token
  is refused at the handshake with 401/403 or later with a text error. Every test frame is built
  from the published layout, not recorded. Upstox streaming is not built.


### Phase g7 — feed quality on screen, the audit-exception watcher; P4 held back (2026-12-12)

- **Feed quality** (Screener > Method, the **Feed quality** panel). Each kept session's `bar_check`,
  newest first (the last 25), with the samples each feed gave, the share of minutes whose high and
  low were caught exactly, and the mean and largest gaps; above it, the same measures per feed
  (quotes, the stream, or both), weighted by the minutes compared, so a streamed session can be set
  against the polled ones. A backfilled session or one rebuilt after a restart has nothing to
  compare and says so. `GET /api/v1/screener/feed-quality` (every role; read only). It reads the
  session files on a worker thread and parses each once per change (keyed by modification time and
  size), since a session file holds every stock's minute bars.
  - *A g6 gap closed:* `bar_check` was documented as kept in the session file but was only in the
    day's final board (the snapshot file, pruned after 90 days). `save_session` now stores it, so it
    is never pruned and is in the nightly backup. Sessions kept before this show "Kept before this
    check existed".
- **The audit-exception watcher.** `backend/scripts/check_audit_exceptions.py` reads the
  `--ignore-vuln` IDs from the `pip-audit` step in `ci.yml` (that file stays the one list) and checks
  each against a `pip-audit -f json` report: still reported with no fix (the exception stands), a fix
  released (bump, then remove the flag), or no longer reported (remove the flag). The
  `audit-exceptions` job runs it on the weekly schedule and on a manual run only; nothing `needs` it,
  so it never blocks a push or the images, and a failed scheduled run is the signal. On 2026-12-12
  all four orjson exceptions still stand.
- **P4 (light/dark switch): shipped the same day, on the operator's word, with light mode at AA.** The
  switch: a System / Dark / Light mode over the existing palettes (Light is the Light palette, Dark the
  last dark palette picked; earlier saved palettes keep working), a nonce-carrying `<head>` script
  that applies the saved choice before the first paint (checked with every script bundle refused),
  a sun/moon button and the command palette. It was first held back because a contrast audit found
  light mode unreadable outside its own tokens (547 of 1,179 measured text elements under AA, against
  113 in dark): the console's styles were dark-only, with about 1,460 literal colours in
  `app/globals.css` and about 160 light-on-dark text classes in the components. Light mode now comes
  from `scripts/build-light-palette.mjs`, which writes `app/light-palette.generated.css` from
  `globals.css`: a `[data-palette='light']` copy of every rule that sets a literal colour, each colour
  converted by what it paints (text darkened in its hue to 7:1 on white; dark panels turned
  near-white; neutral lines flipped; accent fills kept), light values for the tokens the palette
  missed, and Tailwind's light shades pointed at darker ones. `globals.css` itself is unchanged by it,
  so the dark palettes are not touched. Colours set inline in components moved to `--ink-*` tokens.
  `e2e/contrast.spec.ts` now measures 20 pages in both modes, text on gradients included (each colour
  stop over what is beneath it, the worst counting), and passes in both.
  - *Also found, in dark mode (before this phase), and fixed on the operator's word the same day:*
    138 text elements under AA across 10 pages (disabled controls left out, as WCAG allows). Nearly
    all were one grey, `#64748b`, used as the text colour of 115 rules (3.98–4.24:1); it is now the
    `--subtle-foreground` token, `#8090a6`, 4.5:1 or more on every dark surface. Also the primary
    button (white on `#0891b2`, 3.68:1; now `#0e7490`, 5.36:1, with a gentler hover), the Audit
    page's integrity-strip separator, and the chart axis labels on Mission Control and Analysis.
    `e2e/contrast.spec.ts` now measures 20 pages in the default palette on every run.
- **Tests:** the session file keeps the check, and a recovered session's says nothing was
  compared; `feed_checks` (newest first, the limit, an unreadable file left out, the cache);
  the route for every role and its 401; `tests/test_check_audit_exceptions.py` (the IDs read from
  ci.yml, each verdict, an alias match, an unreadable report fails); the logic spec
  `e2e/screener-feed-quality-logic.spec.ts` (rows, reasons, the weighted summary); and the Screener
  page spec (the fixture session's row says why it has no numbers).

---

## 7. Unverified items and known limits

- 2027 NSE holidays and 2026 special sessions (section 4.2).
- PKScreener and smartmoneyconcepts GitHub activity figures (fetched by a sub-agent from GitHub
  pages; not re-read by me).
- TradingView script licences (pages need JavaScript).
- Whether Kite's WebSocket full-mode packet carries OI for futures (O5): the layout has an OI field
  at bytes 48–51 (read line by line for phase g6), but whether the exchange fills it for futures
  needs a recorded session (phase g6's live check). Whether Upstox's expired-instrument data is
  available on the operator's plan is still open.
- Quote-sampled bars understate true minute highs/lows; detectors are tuned on official candles
  and checked on sampled bars in validation. Since phase g6 every close measures by how much
  (`bar_check`), and the streaming feed may narrow it once the live check passes.
- niftyindices.com and nsearchives.nseindia.com terms for scheduled downloads were not reviewed;
  the app already downloads from NSE archives (bhavcopy, filings, `docs/CLAUDE.md`), but see
  question 3.

### Phase g10 — the remaining gaps the operator decided (2026-12-12)

The operator's answers on 2026-12-12: special sessions open the Screener, paper and live trading
(P5); ground real option legs for bearish hand-offs; add the weekly NSE format check, the terms
allowing scheduled downloads (O4, D4); keep the 07:30 filter alongside the minute hand-off (O6:
nothing to build).

- **D4, the weekly NSE format check.** `backend/scripts/check_nse_formats.py` downloads the live
  `fo_mktlots.csv` and the Nifty Total Market list through the same `NseUniverseSources` the daily
  refresh uses, and runs the same parsers. Floors: 100 stock rows and 300 sector rows (live today:
  218 and 751). A file that no longer parses, or falls under a floor, fails the job (`changed`);
  NSE unreachable is a warning only (`unreachable`). CI job `nse-formats` runs on the weekly
  schedule and on a manual run only, and nothing depends on it. Tests serve the trimmed fixtures
  through `httpx.MockTransport`.
- **P5, special sessions open the trading layer.** `market_hours.sessions_ist(day)` lists a day's
  windows: the regular 09:15–15:30 on an NSE trading day, plus each special session entered in
  Settings, at its own hours. `is_market_open_ist`, `session_is_complete` and
  `next_market_event` read them, so the paper and live schedulers run in a special session like in
  the regular one. Nothing else changed: every order still passes the master switch, the kill
  switch, the caps, compliance, the correlation constraint and the naked-options scan, and a test
  pins that none of those modules reads the clock (`test_no_safety_check_consults_the_clock`).
  The live-intent job is shown to run in a special session on a day the calendar closes.
- **Real option legs for bearish hand-offs.** With a broker connected, a bearish setup's strategy
  is in the `options` class with a bear call credit spread on the stock's own options:
  - planned by the paper engine's `plan_entry` (`vertical_spread`, SELL) from the broker's
    instrument master: the soonest expiry with at least `paper_options_min_days_to_expiry` days,
    the call nearest the board's last price sold, the call two strikes higher bought (the paper
    desk's default `spread_width`), one lot each. So it is the spread a default paper enrolment
    opens.
  - priced from the broker's chain for that expiry (`chain_from_entries` in
    `options_grounding.py`), then grounded and scanned by the pipeline (`OptionLegPlan`, passed to
    `run_strategy_pipeline`). `options_legs` records the underlying, expiry and `chain_source`.
  - never invented: no broker, no last price, no listed contract that fits, a chain with no price
    for a leg, or a broker error, and the strategy stays `equity`, the audit row's `option_legs`
    saying why. A bullish setup stays `equity`.
  - `ground_option_legs` now treats a leg its chain quotes no price for (None, or not above zero) as
    not grounded, which the naked scan blocks. The placeholder NIFTY legs of an options strategy
    created by hand are unchanged and now labelled (`chain_source`).
  - The hand-off holds the broker as `OptionChainReader`: `get_option_contracts` and
    `get_option_chain` only (checked in `tests/test_screener_import_closure.py`).

### Phase g11 — lint at zero, no stand-in option prices (2026-12-12)

- **ESLint at zero.** The 57 warnings are fixed; `pnpm lint` runs with `--max-warnings 0`, so CI fails
  on any new one. How each kind was fixed:
  - *A ref written during render* (the "latest callback" pattern in `use-polling`, `ws`,
    `use-focus-trap`, the modal): React 19.3's `useEffectEvent`. The symbol picker's `picked` is
    state, and its "searching" is derived (the answer on screen is not for the text typed).
  - *State set directly in an effect:* a reset when a prop changes is done while rendering
    (agent fleet form, paper desk error) or in the event that causes it (command palette, chat);
    a loading flag is derived from which request the answer on screen belongs to (close and enrol
    dialogs); loads that set state only after an answer arrives are started as an async task in
    the effect, or written as a promise chain; a Settings section loads once on mount through an
    effect event. The analysis page loads a chain where the expiry is chosen, not in an effect.
  - *Browser values read on mount:* `useSyncExternalStore` (`lib/use-media-query.ts` for
    `prefers-*` queries and "hydrated"; the saved theme and power-save flag are a small store in
    `preferences-provider.tsx`, written to localStorage and kept in memory too). Mission Control
    and Settings read their address with `useSearchParams`, each inside a `Suspense` boundary as
    Next requires.
  - The rest: escaped quotes in text, unused variables, a typed gateway summary instead of `any`,
    the signing-key card navigating with the router.
  - The rule flags an effect that calls a named async function even when every state update in it
    comes after an `await`. Those calls are made from an async task started in the effect.
- **Ruff on `backend/scripts`.** CI's `ruff check` and `ruff format --check` now include it (one line
  was too long).
- **No stand-in option prices.** An options strategy made on the Strategies page used to get fixed
  NIFTY legs priced from `mock_option_chain` and marked grounded. Now the route reads the configured
  broker (`get_strategy_broker_adapter`): NIFTY's price, its instrument master and its chain, and
  the strategy gets the same bear call spread the hand-offs get (`src/orchestration/option_legs.py`,
  moved there from the hand-off). Without a broker, a price or a usable chain, the version records no
  legs, the reason (`naked_scan_reasons`: "no option legs: ...") and `naked_scan_blocked`, and its
  `sandbox_passed` is false, so it cannot be promoted. `mock_option_chain` remains only as the default
  of `ground_option_legs` for the grounding tests; nothing in the app prices legs from it.

