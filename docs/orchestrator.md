# The Trading Day Orchestrator

One loop runs the trading day while the app is up (`backend/src/orchestrator/`). This page says what
it does in each part of the day, where its decisions go, and what is still to come. The plan it
follows is the 2026-12-13 plan: day-trader-skill's pipeline, adapted to NSE equity and F&O.

## Turning it on

Off by default. Turn it on from the Today screen (a portfolio manager or an administrator) or in
Settings > Operating values ("Run the trading day"). Either way the change is saved, written to the
audit log, and noted in the decision log ("Turned on by ..."). Off, the loop keeps the clock for the
Today screen and nothing else: it writes nothing and calls no broker.

It trades on paper only. The live path, with its own approvals, is Phase 7.

## The day

| State | When (IST) | What it does now | What it will do |
|---|---|---|---|
| Pre-open | 08:30 to the open | says when the stocks will be chosen | the day's plan, sent to the channels at 09:00 (Phase 5) |
| Open | the open to 14:45 | at 09:30 picks the 10 most traded F&O stocks of the first 15 minutes, then each minute runs the opening-range entry timer on each, both ways | each playbook's plan, odds, size, risk gate and paper order (Phases 3 and 4) |
| Wind-down | 14:45 to the close | keeps watching; no new entries | manages open trades and flattens intraday ones by 15:10 |
| After the close | the close to 18:00 | writes the day's summary | the journal, the review and the daily report (Phase 5) |
| Off | nights, weekends, holidays | nothing | the research queue: replays, walk-forward, the research report (Phase 6) |

A special session from Settings > NSE holidays (Muhurat trading) gets 45 minutes of pre-open, its last
15 minutes as the wind-down and an hour after it.

## The decision log

Every step is a row in `orchestrator_decisions`: when, the state, the step (`state`, `watchlist`,
`setup`, `summary`, `control`, later `plan`, `odds`, `size`, `risk`, `order`), the verdict, the
symbol and playbook if any, the agent it belongs to, one plain sentence of reason, and the numbers
behind it. The Today screen's "Agent chatter" and the reports read it. A breakout is written as "a
match, not a buy": nothing is traded until a playbook is on.

## Replays

A recorded session (the Screener's kept sessions, or the 60-session validation download) can be
played through the same loop, minute by minute: Today > "Replay a recorded day", or
`POST /api/v1/orchestrator/replays`. A replay's decisions carry `mode = 'replay'` and the run's id,
are timed in the session's own clock, and never count as a real day. The real 4 December 2026
session replays in about 4 seconds.

## The parts it uses

- Setups, entry timer, exit plan, Time Machine, budget and the day-trading risk budget:
  `backend/src/engine/daytrade/`, ported from day-trader-skill
  (`docs/licenses/day-trader-skill.md`).
- Bars: the minute Screener live (`screener_minute` must be on, with a broker connected), or a kept
  session for a replay.
- The safety layer stays above it: when it places orders (Phase 3), every one goes through
  `orchestration/risk_gate.py`.

## Not adopted, and why

- VectorBT, LEAN, NautilusTrader: the app has its own vectorised engine and cost model.
- OpenAlgo: the Zerodha and Upstox adapters already exist.
- FinRL, Qlib, FinGPT, MLflow: heavy dependencies against the fast-CI goal. Candidates for later.
