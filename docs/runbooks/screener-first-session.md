# The Screener's first live session

The minute Screener (Screener > Liquidity Board, Order Block Chart, Market Overview) has only run on
fixture candles and recorded test data. This runbook is its first pass on a real session: what to switch
on, what each status means, what to check at 09:16, 09:30, mid-session and after 15:30, and how to
switch everything off. It closes item O2 of `docs/screener/screener-gaps-plan-2026-12-06.md`.

**The Screener is analytics, not investment advice, and it places no order.** It reads quotes and
candles; nothing in it calls an order method or `create_order_intent`, or changes a risk limit
(`backend/tests/test_screener_import_closure.py`). Leave the strategy hand-off off for this pass (step
1.4).

The method (every formula and constant) is `docs/screener/screener-method.md`, also at Screener > Method.

## What you need

| | |
|---|---|
| A trading day | Monday to Friday, not an NSE holiday (Settings > NSE holidays). Start by 09:00 IST, and come back at about 15:45. |
| A broker | Zerodha or Upstox, connected **today** in Settings > Brokers. Both end the session each morning around 06:00 IST, so log in again before 09:15. |
| The stack | on the current `main` (see `docs/runbooks/first-session.md`, Part 0). |
| Optional | a notification channel, for step 1.3. |

Write what you see into **Record** at the end as you go.

## 1. Before 09:15: switch on

1. **The F&O universe.** Settings > F&O universe should list the stocks and their sectors, refreshed
   today: the job runs at 08:20 IST, and once shortly after the backend starts, from NSE's published
   files (cross-checked against Upstox's instrument master when Upstox is connected). If the list is
   empty or the refresh failed, the page says why; the Screener stays **Idle** ("The F&O universe is
   not loaded") until it is there.
2. **The switch.** Settings > Operating values > `screener_minute`: **On**. It is off by default.
3. **Alerts (optional).** Settings > Notification channels: tick **Screener alerts (analytics)** on
   the channel that should get them, then **Send test message**. A channel saved for the first time gets every level except this one. The
   defaults are 5 for the top N (`screener_alert_top_n`) and at most 12 an hour
   (`screener_alert_hourly_cap`); the rules are in Screener > Method, section 9.
4. **The hand-off: leave it off.** `screener_handoff` stays **Off** for the first session. Switch it on
   only once you have looked at a few days' boards, and only with an LLM provider configured (without
   one it does nothing, by design).
5. **Retention.** `screener_snapshot_keep_days` (90) decides how many days of per-minute snapshot
   files are kept. The session files are always kept, and backed up nightly.

## 2. What the status line says

Screener > Liquidity Board shows the state at the top (the same as `GET /api/v1/screener/status`):

| Shown | State | Means | Do |
|---|---|---|---|
| Switched off | `off` | `screener_minute` is off | Step 1.2 |
| No broker connected | `no_broker` | no broker credentials, or a key that was never logged in | Settings > Brokers |
| Broker session expired | `token_expired` | the morning expiry (about 06:00 IST) | Log in again in Settings > Brokers |
| Market closed | `closed` | outside every session (holidays have none; special sessions in Settings count) | Nothing |
| Preparing | `preparing` | the first sweep of the day: loading the universe and its futures | Wait a few seconds |
| Idle | `idle` | no F&O universe loaded | Step 1.1 |
| Live | `running` | sweeping quotes every 5 s; a board each minute, 5 s after the minute | Nothing |

Nothing is computed in any state but **Live**; the page then says why in words and shows no made-up
price.

While **Live**, the line also says where prices come from: **Prices: quotes every 5 s** (the default,
`screener_feed` = `polling`) or **Prices: live stream (Zerodha)** (`streaming`, phase g6). With
`streaming` chosen and the stream not delivering, the board keeps running on the 5-second poll and
an info notice, "Reading quotes every 5 seconds", says why: the stream is connecting, reconnecting
after a drop, was refused by Zerodha (reconnect the broker), or has sent nothing for over 10 s; with
Upstox connected it says streaming reads Zerodha's feed only. Leave the feed on `polling` for the
first session; section 6 is the stream's own check.

**Before 09:15 the line says "Market closed" even with no broker or an expired login**: the session
clock is checked first, the broker only from the session's start. So check Settings > Brokers yourself
before the open (connected today), rather than trusting "Market closed" at 09:00. (Seen on the local
stack, 2026-12-06: switched on, a Sunday, no broker: "Market closed".)

## 3. During the session

### At 09:16

- The state is **Live**, and the first board has been written ("Waiting for the first board" is gone).
- Every stock is off both boards with "warming up": scores start at 09:30, after 15 one-minute bars.
  The notice says so.
- Search a few stocks you know in **Find a stock**: each shows a reason, never a score yet.
- **Market Overview**: breadth (advancers and decliners) against what your broker's terminal shows.
- Note how long the first board took to appear after 09:16:05, and any "partial data" notice (more
  than 20% of the universe with stale quotes).

### At 09:30 and 09:35

- Both boards fill (up to 20 each). Volume and OI need 20 and 21 kept sessions of history. On the
  first day the Screener backfills them from the broker's minute candles after the daily baselines
  (a few minutes at Kite's 3 history calls a second; the backend logs `screener.backfilled` with the
  days written). Until it finishes, and for OI on the days before the last expiry (expired contracts
  are not in the broker's list), the rows say "Not computed: OI" or "volume" rather than guess.
  Note in **Record** when volume and when OI first appear. The other three components (momentum,
  price action, volatility) are scored from today and the daily candles.
- Open the **Order Block Chart** for the top bullish and top bearish stock. Compare the candles with
  your broker's 1-minute chart: open, high, low and close of three or four candles, and the volume.
- Choppy stocks (efficiency ratio under 0.30) and stocks with no clear direction are off both boards
  with that reason.

### Mid-session (around 12:00 and 14:00)

- The board's time advances every minute.
- **Stale** stocks (no quote for more than 2 minutes) are left off; a few are normal (a halted stock,
  a thin one). Many at once usually means the broker's quote calls are failing: check the backend log
  for `screener` warnings and the broker's own status.
- If alerts are on: what arrived, against Method section 9 (once per stock a day per board, at most the
  hourly cap, the cap's own alert says so).

## 4. After 15:30

At the first close-job firing after the last session (every 5 minutes; by about 15:35):

- The board is labelled **Final board of** today, "Not live": rebuilt from the broker's official
  1-minute candles.
- A session file exists: `data_lake/screener/sessions/YYYY-MM-DD.json` (in the backend container:
  `docker exec TradingOS-2.0 ls data_lake/screener/sessions`).
- If the backend was restarted after 15:30, the next firing rebuilds the same final board (marked
  `recovered`) as long as the broker is still connected.
- The session file's bars carry each minute's futures OI (the 7th value of a bar row) for the minutes
  the Screener sampled live: the validation replay (`docs/screener/screener-validation.md`) needs it.

That evening (18:20 IST) old snapshot files are pruned; nightly, the lake backup includes the session
files. Neither needs anything from you.

## 5. Switching off

- **Everything:** Settings > Operating values > `screener_minute`: **Off**. Sweeps and boards stop at
  once; the last board stays on screen labelled "Not live". Kept sessions stay for the baselines.
- **Alerts only:** untick **Screener alerts (analytics)** on each channel.
- **The hand-off only:** `screener_handoff`: **Off**. Strategies it already made stay, like any
  other, and can be deprecated in Strategies.

None of these touches the paper or live trading engines, the kill switches or any risk limit.

## 6. The live stream check (phase g6, optional, Zerodha only)

The streaming feed is built and tested offline against Kite's published packet layout, but three
things about it have no published answer and need one recorded session: how often a stock's tick
comes, whether a future's full-mode tick carries its open interest (O5), and whether a stale access
token is refused at the handshake. Do this on a day after the first session went well.

1. **Record during market hours** (inside the backend container, from `backend/`), for 30 minutes,
   with Zerodha connected today:

       python -m scripts.record_kite_stream record /app/data_lake/kite-rec.jsonl --minutes 30 INFY RELIANCE SBIN HDFCBANK TCS

   It subscribes to the five stocks and their near and next month futures and writes every message
   as it arrived (the file never holds the API key or the token). The summary it prints ends with
   the stream's `state`, `ticks` and `last_error`: `ticks` above 0 and no `last_error` is a pass.
   An expired session shows `refused` (that settles the handshake question too).
2. **After 15:35, report on it:**

       python -m scripts.record_kite_stream report /app/data_lake/kite-rec.jsonl --official --out /app/data_lake/kite-rec.report.json

   - `stream.futures_oi_in_full_mode`: **true** settles O5 (OI follows the ticks); **false**
     means the OI input moves once a minute while streaming, from the futures read the Screener
     makes then. Either way the OI gate keeps its input.
   - `stream.stocks.<SYMBOL>.median_gap_seconds`: how often ticks come (under 1 s is close to every
     trade; about 1 s or more is a snapshot feed).
   - `bars.all`: the share of minutes whose high and low the stream caught exactly, and the mean
     and largest gap to the official candle, in percent of the price. Compare with the
     `bar_check` of a polled session (Screener > Method, **Feed quality**, or the session file's
     `bar_check`).
3. **Keep the evidence.** Copy `kite-rec.jsonl`, `kite-rec.official.json` and
   `kite-rec.report.json` out of the container and send them back: committed under
   `backend/tests/fixtures/kite_stream/`, they make `tests/test_kite_stream_recorded.py` replay the
   real bytes on every CI run.
4. **Only then, try the feed.** Settings > Operating values > `screener_feed`: **streaming**. The
   status line should say "live stream (Zerodha)" within a few seconds of the next sweep; switch back
   to **polling** at any time, and the stream closes at once. After the close, Screener > Method,
   **Feed quality**, shows that session against the polled ones: the samples each feed gave, and
   how often the high and low were caught exactly.

## Record

| Check | Time (IST) | Result | Notes |
|---|---|---|---|
| Universe loaded, stocks and sectors | | | |
| State Live by 09:15 | | | |
| First board written | | | delay after 09:16:05 |
| Scores from 09:30 | | | |
| History backfill: days written (`screener.backfilled`), when volume and OI appear | | | |
| Candles match the broker's chart (4 candles, 2 stocks) | | | |
| Stale or partial-data notices | | | how many, when |
| Alerts received and within the rules | | | |
| Final board and session file after 15:30 | | | |
| Anything that looked wrong | | | |
| Stream check (section 6): ticks, `futures_oi_in_full_mode`, median tick gap, `bars.all` | | | |

Put the findings into `docs/screener/screener-gaps-plan-2026-12-06.md` (O2) and, for anything wrong, a new row
in its inventory.
