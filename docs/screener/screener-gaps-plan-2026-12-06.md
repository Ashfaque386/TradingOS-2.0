# Screener: known gaps after phases (a)–(f), and the plan to close them

Written 2026-12-06, after phase (f) (`9793995` on `feat/orderblock-scanner`). Sources: the known-gaps
sections of the six phase reports, `docs/screener/orderblock-analysis.md` (gap table section 5, phase
entries in section 6, unverified items in section 7) and a re-read of the code. The project-wide
gap analysis (`docs/gap-analysis-2026-10-30.md`) is separate and not repeated here.

The same rules as phases (a)–(f) apply to every phase below:

- Analytics only. Nothing calls an order method or `create_order_intent`, or changes a risk limit.
- Every new route gets an RBAC policy, and every mutation is audited.
- Tests land in the same phase.
- CI stays green: ruff, `ruff format`, `mypy --strict`, bandit, tsc, eslint (at most 76 warnings),
  logic specs, pytest against `tradingos_test`, and the per-module coverage floors.
- Commit, report, then wait for the go-ahead.

## 1. Inventory

Kinds: **Code** (we can fix it here), **Decision** (needs your answer first), **Operator** (needs
your account, data or a live session), **External** (needs facts from a third party).

### Reliability and data safety

| ID | Gap | From | Kind | Impact | Fix | Effort |
|---|---|---|---|---|---|---|
| R1 | A backend restart after the close loses that day's final board. `run_close` needs the in-memory day, so no official-candle rebuild runs and the session file isn't kept. The OI and volume baselines then miss a session, and the hand-off and alerts skip the day. | (c), (f) | Code | Medium: silent data loss on any restart after 15:30 | Close job recovers. If the last session has closed and has no session file, load the universe for that day and run `close_session` from the official candles. | M |
| R2 | Snapshot files (`data_lake/screener/snapshots`) are never pruned, and the nightly lake backup copies Parquet files only (`src/data/backup.py`), so `data_lake/screener/sessions` is not backed up. | (c) | Code | Disk grows by an estimated 20–40 MB a trading day (about 65 KB a snapshot × 375 minutes; not measured on a live session); the baselines can't be restored | Operating value `screener_snapshot_keep_days` (default 90): nightly prune of older snapshot files. Journal links are copies, so they are unaffected. Session files are kept and added to the backup. | S–M |
| R3 | The alert memory lives in the process. After a restart, a stock that already alerted today can alert again after it drops out and comes back. | (e) | Code | Low: one duplicate alert a stock after a restart | Keep the sent keys and the hourly window in Redis with a TTL to the end of the IST day. Priming stays as it is. | S |
| R4 | The hand-off dedupe goes by strategy name, so renaming a hand-off strategy allows a repeat that day. | (f) | Code | Low | Also dedupe on the append-only audit rows (`screener_handoff.strategy_created`, symbol and day), which can't be edited. | S |
| R5 | With no LLM provider, every hand-off gets the same canned fallback code. | (f) | Code | Medium: worthless strategies, wasted sandbox runs | Refuse the hand-off when the router has no usable provider; record and log the reason. Settings shows it next to the switch. | S |
| R6 | pytest wipes any database it is pointed at (`conftest.py` drops and recreates every table). My first phase (f) run was pointed at the dev database `tradingos` and emptied it. | (f) | Code | Medium: one wrong variable wipes dev data | `conftest.py` refuses to start unless the database name contains `test`, with a message naming the variable. | S |

### Data quality and completeness

| ID | Gap | From | Kind | Impact | Fix | Effort |
|---|---|---|---|---|---|---|
| D1 | Bars sampled every 5 s understate the minute's high and low until the official candles replace them after the close. | (c) | Code + Operator | Medium: in-session zones and sweeps can be slightly off | Broker WebSocket streaming (Kite full mode first) into the same bar builder, behind an operating value, with polling as the fallback. Verify against a live account. | L |
| D2 | The OI and volume score inputs are missing until 20 sessions are stored, so the score runs on 3 of 5 inputs for the first month. | (c) | Code | Medium: weaker ranks for about four weeks | Backfill 20 sessions from Kite historical minute candles: cash-stock volume (NSE tokens already work), and current-month futures OI (`oi=1`). The second needs the adapter to look up NFO futures tokens (read-only). | M |
| D3 | The F&O universe cross-check runs only when Upstox is connected. | (b) | Code | Low | Also cross-check with Kite's NFO instrument dump while a Kite session is valid. | S–M |
| D4 | The tests use trimmed copies of NSE's files; a format change would show only at the daily download. | (b) | Code | Low (it already refuses a drifted file with the reason) | A weekly, non-blocking CI job that downloads both live files and runs the parsers. Depends on O4. **Done in g10.** | S |

### Validation and calibration

| ID | Gap | From | Kind | Impact | Fix | Effort |
|---|---|---|---|---|---|---|
| V1 | The validation harness (analysis 2.12, gap row 17, "build with (c), report after (d)") was never built. Nothing measures whether the score or the detectors predict anything. | (c)/(d) | Code + Operator | High: the boards are uncalibrated | Replay N stored or downloaded sessions through the live code path with an injected clock. Measure rank IC per input and in total against forward 15/30-minute ATR-normalised returns, out of sample; chop-gate tuning (first 40 sessions, then tested on the last 20); event studies for blocks and sweeps. Publish `docs/screener/screener-validation.md`, negative results included. Built and tested offline on fixtures; the real run needs 60 sessions of broker data. | M (code) + run |
| V2 | The score weights are set by hand; analysis 2.7 planned a fitted model "once 2.12 has data". | (c) | Decision after V1 | Medium | Decide from V1's results: keep, retune, or fit. Any change is recorded in `docs/screener/screener-method.md`. | S–M |

### Product

| ID | Gap | From | Kind | Impact | Fix | Effort |
|---|---|---|---|---|---|---|
| P1 | Journal P&L is gross of charges. | (e) | Decision (Q7) | Medium: P&L looks better than it was | Estimated charges from the app's existing Indian cost model (`FrictionModel`), labelled estimated, with a net figure; optionally an actual-charges field that replaces the estimate. | M |
| P2 | Bearish hand-offs can come back as long-only strategies. | (f) | Decision | Medium | State the direction in the objective, and for bearish setups ask for constructs the paper engine supports (short futures, defined-risk put spreads) with the matching instrument class. | M |
| P3 | The alert rules are documented in the analysis doc only, not on the Method page. | (e) | Code (docs) | Low | Add a section on alerts to `docs/screener/screener-method.md` and regenerate the Method page copy. | S |
| P4 | No light/dark switch (gap row 23, "Later"). | (a) | Code | Low | A switch over the existing palettes; every token already passes AA in both. | M |
| P5 | Special sessions opened only the Screener's clock, never the trading layer's. | (b) | Decision (Q6) | None today | **Done in g10** (your decision: Screener, paper and live): they open the trading clock too, at their own hours; every order check is unchanged. | M |

### Tests and tooling

| ID | Gap | From | Kind | Fix | Effort |
|---|---|---|---|---|---|
| T1 | The fixture's sideways stock comes out "no clear direction", so the browser specs never show "choppy". | (d) | Code | Adjust the fixture formula so one stock is gated by ER below 0.30; assert the word on the board. | S |
| T2 | Coverage reports `api/routes/screener.py` lines 127–135 as uncovered although a test runs them. | (c) | Code | Find out why (likely code run in a thread or a generator that coverage doesn't trace), then fix the measurement or the test. | S |
| T3 | Four audit-archive tests assume `chattr +a` is unavailable and fail in containers that allow it (a task card was queued in phase (b)). | (b) | Code | Make the tests use the capability where present and skip the "unavailable" branch's assertions otherwise. | S |
| T4 | The console's top bar overflows at 390 px (it is clipped, so nothing scrolls sideways). Not Screener code. | (d) | Code | Let the top bar wrap or collapse below 400 px; add a phone spec. | S |
| T5 | The local browser stack needs CI's environment (login rate limit, fetches off), and a stale `secrets/notification_channels.enc` breaks it after a key change. | (e) | Code | One script that starts the stack with CI's variables, migrates, seeds the users, and removes test-only secret files from earlier runs. | S |

### Operator, decisions and external facts (no code until answered)

| ID | Item | What is needed |
|---|---|---|
| O1 | 2027 NSE holidays (G3) | Enter them in Settings > NSE holidays when NSE publishes the circular. |
| O2 | No live session has been screened yet | Turn `screener_minute` on with a connected broker for one session. A runbook for it is part of phase g2. |
| O3 | The branch exists only in this container | Decide whether to push `feat/orderblock-scanner` (Q4). Until then all of (a)–(f) can be lost if the container is reclaimed. |
| O4 | Terms of use for scheduled downloads from niftyindices.com and nsearchives.nseindia.com were not reviewed | **Answered 2026-12-12:** scheduled downloads are allowed; the weekly check (D4) is in g10. |
| O5 | Whether Kite's WebSocket full mode carries futures OI, and whether Upstox's expired-instrument data is on your plan | Check with the broker account; it decides D1's and V1's scope. |
| O6 | The daily 07:30 Screener's filter (Q5) | **Answered 2026-12-12:** keep both. |
| O7 | An LLM provider before the hand-off is switched on | Configure one in Settings > LLM Providers (R5 enforces it). |

## 2. The plan

Ordered by risk to your data first, then by what unblocks validation. Each phase is one or two
commits, reported and approved like (a)–(f).

### Phase g1 — reliability and data safety (R1–R6) · about 4 days

**Done 2026-12-06** (details in `docs/screener/orderblock-analysis.md`, phase g1).

- **Scope:** R6 first (the test guard), then R1 (recovery after a close-time restart), R2
  (retention and backup), R3 (alert memory in Redis), R4 (hand-off dedupe on audit rows), R5
  (no hand-off without an LLM provider).
- **Tests:**
  - R6: a database name without `test` aborts the run before any table is dropped.
  - R1: a restart after the close, with a fake reader, rebuilds and keeps the final board once,
    and the hand-off and baselines see it. A second firing does nothing. A day with no session
    (holiday) does nothing.
  - R2: pruning keeps N days and never touches session files. The backup manifest lists the
    session files.
  - R3: a second alerter (a restart) with the same Redis sends nothing already sent today; the
    next day starts clean.
  - R4: a renamed hand-off strategy still blocks a repeat.
  - R5: no provider means no strategy, the reason is recorded, and the import closure is unchanged.
- **Acceptance:** the replayed fixture session from phase (c), restarted at 15:45, produces the
  same final board and session file as an uninterrupted run.
- **Rollback:** the retention value set high; everything else is additive.

### Phase g2 — hygiene, docs and the first-session runbook (P3, T1–T5, D4, O2) · about 2 days

**Done 2026-12-06, except D4**, which waits on O4 (details in `docs/screener/orderblock-analysis.md`, phase
g2). T3 needed no code: `9c63e20` (2026-12-05) had already fixed it.

- **Scope:** alert rules on the Method page; the test fixes T1–T3; the top bar at 390 px; the
  local-stack script; the weekly NSE format check (only if O4 allows downloads); and
  `docs/runbooks/screener-first-session.md`: what to switch on, what each status means, what to
  check at 09:16, 09:30, mid-session and after 15:30, and how to switch everything off.
- **Tests:** the specs named under each item; the runbook's steps are run against the local stack
  with the seeded fixture.
- **Rollback:** revert; nothing persistent.

### Phase g3 — complete inputs from day one (D2, D3) · about 3 days

**Done 2026-12-06** (details in `docs/screener/orderblock-analysis.md`, phase g3). The OI half is exact but
covers only the days since the last expiry; the days before it wait on expired-contract data (O5).

- **Scope:** NFO futures token lookup in the Kite adapter (read-only, through the shared limiter).
  Backfill 20 sessions of cash-stock minute volume and current-month futures minute OI when a
  day is prepared and the store has fewer than 20. Each backfilled session is marked as such in
  its file, and the Method page says so. Then the Kite cross-check of the universe.
- **Tests:** mocked Kite responses. The backfill stays within the limiter's rates (fake clock), never
  overwrites a stored session, and leaves a missing input named rather than invented when the
  broker returns nothing. The import closure is unchanged (read calls only).
- **Acceptance:** with a mocked broker, the first prepared day scores on 5 of 5 inputs.
- **Needs:** O5 for the OI part. Without it the volume half still ships.

### Phase g4 — the validation harness (V1, then V2) · about 4 days of code, then a run

**Code done 2026-12-06; run and V2 decided 2026-12-08** (details in `docs/screener/orderblock-analysis.md`,
phase g4). The first run (60 downloaded sessions, 218 stocks, on the operator's stack) is
`docs/screener/screener-validation.md`: the total score showed no measurable rank IC, the 0.3 chop gate held
up on the held-out sessions, and first-test order blocks beat a random minute by about 2 points
before costs. V2: the weights and the gate stay as they are; nothing is fitted. Live sessions keep
each minute's futures OI, so the run is repeated once about 40 of them are kept, the first time the
OI input can be measured; downloaded sessions cannot carry it (O5).

- **Scope:** `backend/src/engine/screener/validation.py` (pure: rank IC, gate dispersion, event
  studies) and `backend/scripts/validate_screener.py` (replays stored sessions, or 60 downloaded
  ones, through the live code with an injected clock; writes `docs/screener/screener-validation.md`). No
  route, nothing scheduled.
- **Tests:** synthetic sessions with a planted signal show a positive IC, and pure noise shows about
  zero. No look-ahead: a forward return is never visible to the minute it is scored at. Results
  are reproducible from a seed.
- **Run:** needs 60 sessions (O2 and g3 give them, or a download from your Kite account).
- **Then V2:** I bring you the results and a recommendation; any weight change is a separate,
  documented commit.

### Phase g5 — product decisions (P1, P2) · about 3 days, after your answers

**Decided 2026-12-08:** P1 both (estimated, and actual from the contract note); P2 short futures
and defined-risk put spreads. **P1 done; P2 done** with two departures, both open questions (a bear
call credit spread in place of a put spread, which the naked-options scan blocks; the instrument
class stays `equity`, because the pipeline's `options` class grounds placeholder NIFTY legs).
Details are in `docs/screener/orderblock-analysis.md`, phase g5.

- **P1:** estimated charges from `FrictionModel` (intraday or delivery from the entry and exit
  days), net P&L beside gross, with an optional actual-charges field. Migration additive. Calendar
  totals show both.
- **P2:** a direction-aware objective; bearish setups ask for short futures or defined-risk put
  spreads (options instrument class). Still nothing past the pipeline; the no-live-path tests
  extend to the options path.

### Phase g6 — streaming bars (D1) · 1–2 weeks, only if g4 shows sampling error matters

**Started 2026-12-08 on your word; code done, the live check open.** g4 could not measure sampling
error (its sessions were downloaded candles), so every close now records it (`bar_check`). The
streaming feed, its fallback and a recorder for the live check are built and tested offline; what
Kite actually sends (tick frequency, futures OI: O5) waits on one recorded session
(`docs/runbooks/screener-first-session.md`, section 6). Details are in
`docs/screener/orderblock-analysis.md`, phase g6.

- **Scope:** a Kite WebSocket client (full mode) feeding the bar builder, behind
  `screener_feed: polling | streaming` (default polling), with automatic fallback to polling on
  disconnect, and the same status words. Upstox later.
- **Tests:** recorded binary packets decoded; reconnect and fallback; bars equal to the official
  candles on a recorded session.
- **Needs:** O5 and a live account to verify.

### Phase g7 — feed quality, the audit-exception watcher, P4 (2026-12-12)

**Done, P4 included (2026-12-12).** P4 was first held back for a decision, then made AA in both modes
on the operator's word (`docs/screener/orderblock-analysis.md`, phase g7). The Method page shows each kept
session's `bar_check` (now also kept in the session file, closing a g6 gap), and a weekly CI job
fails when an ignored pip-audit advisory gets a fix. The light/dark switch is built and tested but
not shipped: a contrast audit found light mode unreadable across most of the console (547 of 1,179
measured text elements under AA, against 113 in dark), because the console's own styles are
dark-only. Details and numbers are in `docs/screener/orderblock-analysis.md`, phase g7.

### Phase g8 — follow-ups from g7: graphics contrast, backtest metrics (2026-12-12)

**Done.** Console-wide rather than Screener work, picked from what g7 turned up.

- **Graphics, controls and focus at WCAG AA (1.4.11, 2.4.7).** `e2e/contrast-graphics.spec.ts`
  measures, in both modes on 20 pages, chart marks (lines and solid fills; gridlines, axes and
  translucent areas left out), the boundary of every form control (its border or fill, or the box
  its wrapper draws), and the focus indicator of the first 12 tab stops, all at 3:1. Fixed:
  `--chart-1` to `--chart-5` were never defined, so Recharts series drew black (Mission Control's task
  trend, the Backtests equity curve); form controls had 10% white borders (about 1.3:1), now
  `--control-border` through one unlayered rule; three borderless inputs in the agent memory panel and
  the Users table's role select got a box; chart line colours moved to palette tokens.
- **Backtest metrics with a fixed shape.** The API's `metrics` was a free-form dictionary; a run stored
  with a partial one (the go-live seed writes `{"win_rate": 0.5}`) crashed the Backtests page.
  `BacktestMetricsResponse` always carries every field, null when missing.

### Phase g9 — every chart judged, every layout checked (2026-12-12)

**Done.** Console-wide, following g8.

- **Every chart drawn with data.** `e2e/contrast-graphics.spec.ts` gained a chart tour per mode: it
  seeds data (recent lake bars, a Screener session, the paper desk's credit spread, a paused run's
  tasks, a backtest with a Monte Carlo result through the API) and visits Market Analysis with every
  overlay, the Screener chart, the backtest's equity and Monte Carlo panels, the paper desk payoff and
  Mission Control's trend, requiring each to draw marks before judging them at 3:1. Shown to fail on
  a dim line (`#1e293b`, 1.22:1).
- **Layout at 390, 768 and 1280 px, both modes.** `e2e/layout.spec.ts` fails on a page scrolling
  sideways, content off the window outside a sideways-scrolling box, content sticking out of its
  panel, and a control cut off by a box that hides its overflow (judged per direction). Fixed: the
  Orders pre-trade form (cut at every width), the Users matrix (its role select and buttons were out of
  reach on a phone: `overflow: hidden` won over `.table-scroll`), the strategy board (it widened the
  page by 112 px at 1280: it now scrolls inside itself), the Audit filters and the Backtests header
  (off a phone screen), the equity readings table and the gateway version rows.

### Phase g10 — the gaps you decided (D4, P5, real option legs) (2026-12-12)

**Done.** Your answers: special sessions open the Screener, paper and live trading; ground real
option legs; add the weekly format check; keep the 07:30 filter.

- **D4:** `backend/scripts/check_nse_formats.py`, CI job `nse-formats` (weekly and manual runs,
  non-blocking). A file that no longer parses fails it; NSE unreachable only warns.
- **P5:** special sessions open `is_market_open_ist` at their own hours, so paper and live trading
  run in them. The safety layer is unchanged and reads no clock (pinned by a test).
- **Real option legs:** with a broker connected, a bearish hand-off is an `options` strategy with a
  bear call credit spread on the stock's own options, planned by the paper engine's planner and
  priced from the broker's chain. Without real data it stays `equity` and the audit row says why.
  Details in `docs/screener/orderblock-analysis.md`, phase g10.

### Phase g11 — lint at zero, no stand-in option prices (2026-12-12)

**Done.**

- **Lint:** the 57 ESLint warnings are fixed and CI allows none (`--max-warnings 0`). CI's ruff steps
  now cover `backend/scripts` as well. How each kind was fixed is in `docs/screener/orderblock-analysis.md`,
  phase g11.
- **Option legs:** an options strategy made on the Strategies page gets a real bear call spread on
  NIFTY from the broker's chain (the same builder as the hand-offs, now in
  `src/orchestration/option_legs.py`). Without real data it records no legs, says why, and is
  blocked before paper trading. The placeholder NIFTY legs priced from a stand-in chain are gone.

### Later

- Upstox streaming (the other half of D1), checkable only against a recorded Upstox session.

## 3. Decisions needed before starting

1. **Push the branch (O3)?** This is the most urgent: everything from (a) to (f) exists only in this
   container.
2. **Start with g1?** That is my recommendation; g2 can run alongside it.
3. **Journal charges (P1):** estimated from the cost model, entered by hand, or both?
4. **Bearish hand-offs (P2):** allow short futures and put spreads, or keep long-only and hand off
   bullish setups only?
5. **Downloads (O4):** keep scheduled NSE downloads (and add the weekly format check), or move to
   uploads only?
6. **Streaming (D1):** build it regardless, or only if the validation in g4 shows it matters?
7. **Snapshot retention (R2):** is 90 days right?
8. Still open from before: 2027 holidays (O1). (O6 and P5 were answered on 2026-12-12.)
