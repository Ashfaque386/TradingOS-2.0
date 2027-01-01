# The Trading Day Orchestrator

One loop runs the trading day while the app is up (`backend/src/orchestrator/`). This page says what
it does in each part of the day and where its decisions go. It follows day-trader-skill's pipeline,
adapted to NSE equity and F&O. The phases and stages in the headings are the order it was built in
(13 to 24 December 2026).

## Turning it on

Off by default. Turn it on from the Today screen (a portfolio manager or an administrator) or in
Settings > Trading desk ("Run the trading day"). Either way the change is saved, written to the
audit log, and noted in the decision log ("Turned on by ..."). Off, the loop keeps the clock for the
Today screen and nothing else: it writes nothing and calls no broker.

It trades on paper until "Trade on" says otherwise ("Live mode", below).

The playbooks trade only while their own switch is on: Settings > Trading desk, "Trade the
playbooks" (`orchestrator_playbooks`, off by default). Off, setups are noted and nothing is
traded. The values that bound them sit beside it, with what a fresh install starts with: trades a day
(5), the target in R (2), the least edge over break-even (0 points) and selling short during the day (on). The
money limits are in Settings > Risk limits, where a change needs two people unless "Ask a second
person" is off (Settings > Security): the capital (₹5,00,000),
the most a trade may lose (₹2,500, costs included) and the most a day may lose (₹7,500).

## The day

| State | When (IST) | What it does |
|---|---|---|
| Pre-open | 08:30 to the open | says when the stocks will be chosen |
| Open | the open to 14:45 | at 09:30 picks the 10 most traded F&O stocks of the first 15 minutes, and NIFTY and BANKNIFTY when their bars are there; each minute manages the open trades, then looks for the playbooks' setups on each and takes a setup through the trade pipeline, in cash, futures or options |
| Wind-down | 14:45 to the close | no new entries; manages the open trades to their stop, target or 15:10 |
| After the close | the close to 18:00 | writes the day's summary, and the daily report at 15:45 |
| Off | nights, weekends, holidays | nothing, but for the evening research ("Off-day research", below) |

A special session from Settings > NSE calendar (Muhurat trading) gets 45 minutes of pre-open, its last
15 minutes as the wind-down and an hour after it.

## The playbooks (Phase 3)

Three equity intraday playbooks, one trade a stock a day, each setup weighed once:

| Playbook | Setup | Stop |
|---|---|---|
| Opening-range breakout (`orb`) | the first 5-minute close beyond the 15-minute opening range | the range's midpoint |
| Order-block retest (`ob_retest`) | the minute price first comes back into a fresh order block | just beyond the block |
| Sweep reversal (`sweep_reversal`) | the minute price pokes past a liquidity level and closes back inside | just beyond the poke |

A setup then goes through day-trader-skill's steps, each one a decision with its agent:

1. the exit plan: the playbook's stop, a target at the operator's R, out by 15:10 (market-analyst);
2. the odds: the Time Machine replays the rest of the day 4,000 times from the stock's own last 30
   kept sessions, seed 19, after costs; under the minimum edge it is skipped (backtesting-agent),
   and, once "Least expected result" is set, so is one whose average R after costs is under
   it;
3. the size: the most a trade may lose, costs included, and the largest position, a share of the
   capital (10% unless another was approved; portfolio-manager);
   once "Most a trade may cost" is set, a trade whose round trip costs more than that share of what it
   risks at its stop is skipped;
4. the day-trading risk budget: the day's loss at every entry's stop, trades a day, the entry window
   (09:30 to 14:45), shorts, the F&O ban list and the results calendar (risk-manager);
5. on a real day, the risk gate: the paper kill switch first, then compliance (risk-manager);
6. the paper fill at the setup's close, with India's intraday costs (execution-agent).

The costs in the odds and the size are priced at the quantity the trade will take. Until 2026-12-22
they were priced at what the most a trade may lose alone allows (500 shares at a 5-rupee stop), while
the 10% position cap took about 50: the brokerage is a flat ₹20 an order only above ₹66,667, so the
costs read two to three times cheaper than they were. The two cost guards (`orchestrator_min_expected_r`,
`orchestrator_max_cost_r`) ship unset, which is off: the off-day research tries them and proposes one
only when it does better on days it never saw. "Least expected result, NIFTY and BANKNIFTY"
(`orchestrator_index_min_expected_r`) is the first one's value for index setups; unset, they are held to
the same one as stocks. Until 2026-12-29 an option trade's costs were left out of its odds; they now count
as the share they are of what the option loses at the stop.

Each minute an open trade is checked on the minute's bar: the stop first (a bar through both is the
stop, a gap through it fills at the open), then the target, else out at 15:10. An exit is never held
back by a day limit; on a real day a tripped kill switch holds it, and the log says so. The trades are
in `orchestrator_trades` (`GET /api/v1/orchestrator/trades`); the paper ones count in the paper
equity the kill switch watches, a replay's never do.

NSE's F&O ban list and results calendar are downloaded at 08:15 (`backend/src/data/nse_lists.py`,
under the same `fo_universe_fetch` switch as the F&O list) and kept by day in `nse_daily_lists`.
A day nobody downloaded is checked against nothing, and the risk step says which list was missing. A
calendar that was read and has no results meeting today is kept as an empty list, so it is not missing.

## Futures and options (Phase 4)

What a setup is traded with is an operating value, "Trade the setups with": cash (the default),
futures or options. Every setup still plans on the underlying: its stop, target, odds and exits are
the underlying's, and the instrument is valued off the underlying's price
(`backend/src/orchestrator/instruments.py`, `backend/src/engine/daytrade/derivatives.py`).

- **Futures:** the near-month future (the next with at least `paper_options_min_days_to_expiry`
  days to run), in whole lots of NSE's lot size, with futures costs. The position cap counts its
  whole contract value; "Margin for a future" (15%) is what it ties up.
- **Options:** a long at-the-money call or put, a debit spread (that, with the option two strikes
  out sold), or a credit spread (the at-the-money option on the other side sold, hedged two strikes
  out: a bull put spread on a buy setup, a bear call on a sell). "Auto" buys the option, or a
  debit spread when the options' volatility is at least 1.25 times the stock's own. No bought
  option dearer than "Dearest option to buy" (60% a year). Sized in whole lots on everything it can
  lose: the premium, or the spread less the credit, and the costs, with "Lost to an option's bid and
  ask" (1% of each leg's price, each way) among them. A trade that would lose after costs even at its
  setup's target is not taken: most one-strike spreads are.
- **An index's option** (NIFTY and BANKNIFTY) is judged as shares and futures are, by what one lot loses at
  the setup's stop: valued at 15:10, when it has lost the most time, with both ways' costs. A second limit
  holds what it may cost, "Most an index option may cost" (`orchestrator_max_option_cost`, ₹20,000, a risk
  limit), because the whole price can be lost if nobody watches the stop. "Auto" buys one option: the nearest
  strike, or the first of the next six further out that fits both. On a real day it is bought at the
  broker's asking price, valued each minute and sold at what buyers bid, and says so when the broker gives no
  bid and ask; then, and on a past day, "Lost to an index option's bid and ask" (0.2% each way) stands in.
  **Before index options are ever traded live** the stop needs an order at the broker: with the app or the
  laptop stopped, a paper trade costs nothing and a real one could lose all it paid.
- **What fits the money.** One lot is the least that can be traded, so it is held against the most a
  trade may lose and the largest position before the odds are worked out. An option trade that is
  too big is tried narrower: "auto" goes from buying the option to a debit spread two strikes wide,
  then one; a spread from two strikes to one. A setup nothing fits says so. The same check runs over
  every F&O name each evening (`backend/src/orchestrator/fit.py`) and is shown on Strategy >
  Playbooks ("What fits your money"); a name it rules out gives its place on the morning's watch list
  to the next most traded one, and the plan says which. On 24 December 2026, with ₹2,500 a trade and
  ₹50,000 a position: no future fits (one NIFTY lot is worth ₹16,45,137), and 116 of 220 names have an
  option trade that does, NIFTY's one strike wide.
- **A stock new to the F&O list.** The odds need 20 full past sessions of a stock. NSE adds stocks to the
  list now and then, and the Screener keeps only what was on it each day, so on the first morning it
  downloads a new stock's last 25 sessions into `added_sessions/` beside its own (about 12 seconds for
  seven stocks, before 09:20). A stock that still has fewer than 20 when the day's stocks are chosen
  gives its place to the next most traded one, and the plan names it. With nobody's history kept (a new
  install) the choice stays the most traded. On 30 December 2026, before this, three of the ten watched
  stocks had joined that day and all six of their setups were refused for want of history.
- **Expiries** (NSE, from 1 September 2025): Tuesdays, a holiday moving one back; stocks and
  BANKNIFTY monthly, NIFTY weekly too. Never a position on its own expiry day.
- **Indices:** NIFTY and BANKNIFTY setups need futures or options; in cash they are noted, not
  traded, unless "NIFTY and BANKNIFTY setups" (`orchestrator_index_instrument`) says otherwise: futures,
  options, or whatever fits, which takes the future when one lot fits the limits and one option when it does
  not. They trade on paper only (live trades stocks only), and the plan alert says which it is, or that an
  index is only watched because neither fits. Over the 11 recorded days that could trade (11 to 28 December
  2026) whatever fits took 3 trades with a least expected result of 0R and won all three (+₹10,551,
  modelled), none at +0.1R, and 19 with no filter (11 won, +₹19,561); futures took none. Eleven days show
  that it works, not that it pays. The minute Screener keeps the indices' bars from Phase 4 on, in
  `index_sessions/` beside its sessions (never on its boards), and backfills its last 21; `python -m
  scripts.backfill_index_bars` fills a store's older days from the broker (by default the
  validation download's).
- **Prices.** A real day takes the future's own last price (the basis is held for the day) and the
  option chain's prices, then marks the options by Black-Scholes at the chain's implied volatility.
  A past day is priced from NSE's own closing prices of the session before it (never its own close,
  which nobody knew that morning): the future at its basis then, each strike at the volatility its
  close implies, and only contracts somebody traded. `backend/src/orchestration/fo_prices_job.py`
  downloads them at 19:30 and 08:25 while NSE downloads are on, one small file a session in
  `<data lake>/fo_prices/`, and fills in the days before every recorded one. A day with none is
  modelled as before: the future at the underlying's price, the options at the stock's own realised
  volatility on a modelled strike grid. Either way the trade says so. The F&O ban list blocks a new derivative position, never a cash one.

A replay can be run with what-if values that apply to it alone: the instrument, the option
structure, the capital, the most a trade and a day may lose, the position cap (Today's replay
picker, or `POST /api/v1/orchestrator/replays`).

On the real 4 December 2026 session with ₹25 lakh of capital and ₹10,000 a trade: futures took 3
trades (TCS, HDFCBANK, INFY, all to their targets, +₹4,965 after costs, modelled); long options
took none (one month-out at-the-money lot can lose ₹15,000 to ₹60,000); credit spreads took 4
(−₹738).

## Alerts, news and reports (Phase 5)

Three alert levels a channel subscribes to in Settings > Alerts (a channel saved
before Phase 5 has to tick them): **plan** (the opening bell, the day's plan when the stocks are
chosen, an NSE announcement about a watched stock), **trade** (each paper entry with its stop,
target and odds, each exit with its P&L after costs, a held exit, an open trade's move past "Tell me
when a trade moves" once each way, the flat-by reminder five minutes before 15:10, an announcement about a stock
with a trade open) and **report** (the reports below). Only the live loop alerts; a replay never
does. Each alert is the decision's own sentence (`backend/src/orchestrator/alerts.py`).
An alert that cannot get through (the channel unreachable, busy or failing) is sent again up to
three times over about a minute and a half; a refusal is not (`backend/src/notifications/dispatch.py`).

NSE's corporate announcements for the day are read every 10 minutes from the pre-open to the close
(`news.py`, under `fo_universe_fetch`), day-trader-skill's news tool for NSE: an announcement new
since the last look, about a watched stock or one with a trade open, is a `news` decision and an
alert; it is never said twice, a restart included. A person decides what it means: nothing trades on
it.

The reports (`reports.py`, `orchestrator_reports`): the day's at 15:45 on a trading day, the week's
on Saturday at 09:00. Each says the paper trades closed and won, the P&L after costs, the average R
(net over what the trade could lose at its stop), the best and worst, each playbook, and how many
setups were weighed and why the rest were not traded. Trades > Journal shows them: totals for a period, the P&L calendar, the equity curve, each playbook and
instrument, and each trade with its chart, its odds and the decisions behind it.

Each report also says what the refused setups would have made (`refused.py`): each one followed on
the day's recorded prices from the minute it was seen, with its own exit plan, the exit rule a paper
trade is watched by, the app's size as if it were the only trade, and the app's costs. An index
setup is followed in the option picked for it. Those without a workable stop, a contract, a size or
prices are counted apart. Trades > Reports lists a day's one by one. It changes no setting.

Each closed trade is checked for the day's mistakes, by rule (`reports.mistakes`): stopped within 15
minutes, costs over half an R, taken on odds with a negative average R after costs, held to the
session's end. The daily report counts them and lists the trades; the Evaluator's review is given the
counts; the weekly report names, for each, what the off-day research tries against it. The loop is a
mistake, a study, a proposal, and a person's yes: no agent changes a setting.

## Off-day research (Phase 6)

On a day without a session, or after 19:00 on one, once a day while "Evening research" is on
(`orchestrator_research`), a study plays the playbooks again on the last recorded days, as many as "Days
the research replays" says (60; `backend/src/orchestrator/research.py`):

1. each day's setups are found once, by the same loop as a live day, with a stand-in trader that
   notes them;
2. those setups go through the real trade pipeline with the current settings and with one setting
   changed at a time, a step either side: the target, the stop buffer, the minimum edge, the cost
   guards, the closest stop, the largest position, a playbook left out, selling short, and what
   stocks and indices are traded with. The report also says where R goes with the current settings:
   before costs, the costs, after them. Trades stay in memory: a study writes no trades and no
   decisions. The odds use 1,000 replays (seed 19). One day's prices are in memory at a time
   (`for_one_day`): sixty at once ran a machine out of it;
3. the optimization agent is asked for a few more changes to try ("Changes the AI may try each
   evening", 4; 0 asks for none). It is shown only the older half of the days, and which of its
   ideas were tried lately, not how they did. Its answer is data: a setting, a value and a sentence,
   and only what the ranges allow is played, by the same code (`backend/src/orchestrator/ideas.py`);
4. walk-forward: the days are split in time order into four parts; for each of the last three, the
   variant with the best average R (after costs) on the parts before it, with at least 8 trades, is
   judged on that part beside the current settings. An agent's idea can be picked for the last two
   only, the days it was not shown;
5. a change is proposed only when one variant was picked in two parts or more, beat the current
   settings in each, and did at least 0.05R better over them all (an agent's idea 0.1R: new ones are
   tried every evening, and luck finds some), over 20 trades or more. One that puts more money
   into a trade must also have made money there, without a much deeper losing run.

**What it may try** is on Strategy > Research ("What the research may try"): each setting on or off,
and its lowest and highest (`research_ranges`, `backend/src/orchestrator/research_ranges.py`). An
administrator changes them, and each change is in the audit log. The capital, the losses allowed, live
trading and the largest position's ceiling are not among them, so no study can propose one.

The study, its report and its proposals are kept (`research_studies`, `research_proposals`) and
shown on Strategy > Research, which can also start a study now. A proposal changes nothing
until a person approves it there: an administrator or a portfolio manager for a setting, saved
exactly as Settings does; an administrator or a risk manager for the largest position, which is a risk
limit, so the approval asks for the change as Settings > Risk limits does and a second person still
agrees to it (unless that is off). All of it is in the audit log. A newer proposal for the same value
supersedes a pending one. A study takes about a minute a day studied. One that a stop of the app
cut off is closed as failed when the app starts again, as a backtest is, and the evening's is run
once more that day.

### New rules, on years of prices

A study changes the settings of the rules the desk has, over the last weeks. Whether any rule is worth
trading is a larger question, asked of five years of one-minute prices (January 2027: over them the
opening-range breakout is no better than chance on NIFTY, and loses on large stocks once costs count).

- **The prices**: `backend/src/data/minute_history.py`, `<data lake>/minute_history/`: the F&O stocks,
  NIFTY, BANKNIFTY and India VIX, from the broker, "Years of past prices for testing new rules"
  (`minute_history_years`, 5; 0 is off). `minute_history_job.py` looks every 20 minutes and works only
  after the day's study, never between 8 AM and 7 PM on a trading day. It goes on where it stopped. A
  split or a bonus changes the broker's past prices, so a name whose last kept day no longer agrees is
  fetched again. The nightly backup leaves them out: they can be fetched again.
- **The rules**: `backend/src/engine/rules/`. Same-day ones on the stocks (as shares) and on NIFTY and
  BANKNIFTY (as one bought option, priced by a model from the VIX of the day before): opening range,
  break of yesterday's high or low, opening gap, return to the day's average price, late-day momentum.
  Rules that buy shares and hold them 1 to 10 days: new high, dip in a rising trend, strongest stocks.
  Trades are sized to the desk's limits and pay the desk's costs, and 0.03% for the bid-ask gap.
- **The verdict** (`judge.py`): the last of the five years is hidden. A rule passes when it made money
  after costs in at least three of the four shown years and over them all, its average is three standard
  errors or more above zero (the trades of a day count as one), and then, looked at once, the hidden
  year made money too. A rule that holds for days must also beat holding the whole list over the same
  days, because today's list has only the stocks that did well enough to stay on it.
- **What is tested**: a list of 20 first, then up to `orchestrator_research_ideas` a night the
  optimization agent picks from the same rules inside fixed ranges (`rule_ideas.py`). It sees the shown
  years only, writes no code and decides nothing. `rule_tests.py` runs them under the study's lock and
  keeps every result (`rule_tests`), the failures too. The same test never runs twice.

Strategy > Research lists them all. A rule that passes is told once (a `report` alert) and changes
nothing: adding it to paper trading is a person's decision and separate work.

## Live mode (Phase 7)

"Trade on" (`orchestrator_mode`) is paper or live, read when a session starts: a change during one
takes effect the next session. Only an administrator changes it, or live autonomy. Live trades
stocks only, intraday (MIS): the brokers' adapters send every order to NSE's cash market, so
futures and option structures stay on paper (the decision log says so for each).

In live mode every step up to the order is the same as on paper, and the risk gate runs against
the live kill switch. A live trade is sized so that its position cap still holds at the dearest
fill it may take (half the stop's distance past the plan). Then, instead of a paper fill, the order
becomes a ticket (`backend/src/orchestrator/live.py`, table `orchestrator_live_orders`):

- **an entry waits for a yes that names it**: its exact words, such as `BUY 44 SBIN K7Q2`, the code
  taken from the order's fingerprint. A vague "yes", "ok" or "approve all" is refused, as is another
  order's words (day-trader-skill's broker rule). It waits `orchestrator_ticket_seconds` (120 s),
  then expires. The `approval` alert says what is asked and the words, on the operator's channels;
  the yes is given on the Today screen (Live orders) by an administrator or a risk manager, the tier
  that signs off live trading. A channel's reply does not approve anything.
- **live autonomy** (`orchestrator_live_autonomy`, off): on, the orchestrator approves its own
  entries and sends them at once.
- **the stop goes to the broker as an order**, within seconds of the entry filling, and rests there:
  it works with the app, the computer or the internet down. It goes with the entry's yes. Its trigger
  is the plan's stop on the stock's own price step (from the broker's list), rounded toward the
  entry. If the broker refuses it, or it is cancelled there, an alert says so and the app watches
  the stop itself each minute, as it does on paper.
- **exits go with their entry's yes** too, at once: the target, the flat-by time, the end of the
  session. A stop never waits for a person. One not sent is said once and tried again each minute.

Right before the broker, `submit` checks, in order: the ticket is the order that was approved (its
fingerprint worked out again), it has not expired, a broker is connected, a fresh quote the exchange
stamped today, for an entry that the price has not run past its stop or target or more than half
the stop's distance from the planned entry, that its stop can be put on the stock's price step, and
that the account's margin covers it; then the risk gate in live mode (the live kill switch first, then compliance with the exchange's own price band).
Only then a market order. Any refusal leaves the ticket `failed` with its reason, in the decision
log, the alerts and the audit log.

A trade opens only when the broker's order book says the entry filled, at the broker's average
price, and closes when its exit fills, at the broker's price; a rejected or cancelled order opens or
closes nothing. While the broker holds an order, or one waits for a yes, the loop reads the order
book every five seconds; it expires late tickets, sends an entry a person approved if the approval's
own request did not, and says each change once.

**Never two exits.** Two orders that close one trade could both fill, and the second would open a
position. The decisions are in one small file with no broker, database or clock in it
(`backend/src/engine/risk/live_exit.py`, in the mutation tests), and `submit` asks it before every
stop and exit, with the trade locked:

- an exit passes all its own checks first (a tripped kill switch refuses it, and the stop stays
  where it is), then cancels the stop, and reads the order book until the broker says how the stop
  ended. If the stop had filled, that was the exit. If it filled in part, the exit is for the rest.
  Not confirmed, the exit waits;
- when the price reaches the stop, the broker's order goes first. The app cancels it and sells only
  when it has not filled 45 seconds later;
- an order that closes a trade is refused at another broker than the one the trade is at;
- before a stop or an exit the broker is asked what it holds. Fewer shares than the trade has left
  means they were closed there, by a person or by the broker's own end-of-day closing (Zerodha:
  3:12 PM for these stocks, two minutes after the app's 3:10): nothing is sent, an alert says so,
  and the record is closed after the session at the last price seen. A broker that does not say
  does not hold an exit back.

**An answer that was lost.** Every ticket is written as `unknown` before its order leaves, and every
order carries a tag made from its ticket. No answer, or the broker's own failure (a 5xx), leaves it
`unknown`: nothing is sent again, and the order book is searched for the tag. Only when it is not
there 30 seconds later (an entry: two minutes) did it never arrive; an exit or a stop is then sent
again. Only the broker's own no (a 4xx) counts as refused.

**Filled in part.** The brokers turn a market order into a limit order at their protection price, so
one can stay open. An entry or exit still open after 10 seconds has the rest cancelled: the trade is
the part that filled, with its own stop, and what is left of an exit is sent again.

After a restart the tickets are the record: what the broker holds, what has closed, and an entry
that filled while the app was down are all read from them.

The first live session stays the operator's to run (`docs/runbooks/first-session.md`).

## Safety before live (one pipeline, stage B)

- **Dry run.** "Trade on" = dry run runs the live path in full with no person's yes: each ticket
  goes through every check `submit` makes against the broker (a fresh quote, the price against
  the plan, margin, the live risk gate) and stops before the order (`dry_run`; a dry run's ticket
  is never sent, whoever asks). Nothing opens: there is no fill.
- **The go-live gate** (`backend/src/orchestrator/go_live.py`). "Trade on" = live is refused, with
  the reasons, until the gate passes on the orchestrator's own record: 30 closed paper trades on
  real prices, 21 days since the first, a win rate within 20 points of the latest research study's,
  10 clean dry-run days in a row (a day with a dry-run ticket that passed every check and none
  refused for the system's own reason: no broker, an unreadable quote or margin, a changed ticket,
  the broker refusing). Then an administrator or a risk manager asks for the sign-off on
  System > Go live, and someone else of those roles approves it there. A sign-off is good for seven days.
- **Asking a second person** (`second_person`, Settings > Security, on by default) can be turned off by an
  administrator who runs the app alone. The person who asked may then approve the go-live sign-off and
  their own change to a risk limit. Nothing else gets looser: the gate's record, the kill switches and every
  check on an order are the same, and asking, approving and putting in force are each still written to
  the audit log, with whether one person did both. Turned on again, a sign-off its own asker approved
  stops counting at once; a limit already in force stays.
- **The live kill switch** measures the orchestrator's live trades too: realized after costs at
  the broker's fills, open ones at the broker's quote (`orchestration/equity.py`).
- **Correlation.** The risk gate refuses an entry whose stock's last daily returns follow NIFTY's
  more closely than `orchestrator_max_correlation` (0.85); index trades are not checked.
- **Money limits.** Capital, the most a trade and a day may lose, and the largest
  position are risk limits now (Settings > Risk limits): one person stages a change, another
  confirms it (the same one, with "Ask a second person" off), and the applied value reaches the engine at once and after a restart. They are no
  longer operating values. The largest position can be set no higher than its ceiling, a risk limit
  of its own (25% unless a person changes it). The size step and the risk gate both hold to the lower
  of the two (`backend/src/orchestrator/house_limit.py`): until 25 December 2026 the gate kept a fixed
  10%, so a larger approved position would have been refused there.

## The agents, the reports and the backtests (one pipeline, stage C)

- **The agents are the orchestrator's roles**: each decision names the agent whose step it was, and
  Agents > Team shows each one's work today (`GET /api/v1/orchestrator/agents`). Four also write,
  through the LLM router, when a model is configured and the agent is on
  (`backend/src/orchestrator/agents.py`): the News agent reads an NSE announcement about a watched
  or traded stock; the Market analyst reads the day's plan (with the plan alert, in the
  background); the Evaluator reviews the daily and weekly reports; the CEO chat answers with the
  desk in front of it. Their words are shown and kept; nothing reads them to decide a trade. A
  model that is off or too slow leaves them out, and no trading step waits. Each AI model in the
  order set in Settings has 45 s for these; DeepSeek has 90 s for a chat answer, and any model
  10 minutes for a study's question, because models that think first are slow
  (`backend/src/agents/llm_router.py`). A model that fails is logged with the reason and how long
  it took (`llm_router.provider_failed`), and the next one is asked. A review says which AI wrote it,
  and whose place it took.
- **The memory** (Agents > Memory, `backend/src/memory/`, Qdrant): every paper day's lesson
  (`lessons.py`) and what people add. A review is given the last three days' lessons and the earlier
  ones most like today's; the CEO chat gets those closest to the question. The model that finds them
  is the one chosen on the page; when it does not answer within 10 s, one built into the image
  (`builtin_model.py`: bge-small-en-v1.5, no network) does its job until it answers again. Each
  model has a copy of the notes of its own, the built-in one always, and a copy that missed some is
  brought up to date before it is used. A lesson the memory could not take is stored later.
- **Investor reports and the portfolio** read the orchestrator's own trades: paper and live apart,
  after costs, by playbook. The allocation advice between strategies is gone from the page.
- **Backtests** replay the playbooks on recorded sessions (`backend/src/orchestrator/backtest.py`,
  table `playbook_backtests`): the days, the playbooks and settings to change (target, stop buffer,
  edge, instrument, money limits) are chosen on the page; each day's setups are found as a live day
  finds them and played through the real pipeline in memory. One heavy job at a time: a backtest
  and a research study share a lock.
- **Playbooks** (`/strategy`) opens its section: each playbook's rules, the steps before every
  trade, the settings and limits, and its 90-day record, paper and live.

## The one pipeline (stage D)

The orchestrator is the app's only trading pipeline. The older one (agent-made strategies with
paper and live subscriptions, shadow mode, live order intents, the agent organisation's runs and
tasks, the strategy-code sandbox and the old backtest engine) was deleted with its tables on
2026-12-15. What it shared with the orchestrator stayed: the risk gate, kill switches, compliance,
the correlation constraint, the go-live gate, approvals, the brokers, notifications and audit.
What needs a person is in System: engine alerts and the daily jobs under Health, the sign-offs under Go live.

## The decision log

Every step is a row in `orchestrator_decisions`: when, the state, the step (`state`, `watchlist`,
`setup`, `signal`, `exit_plan`, `instrument`, `odds`, `size`, `risk`, `order`, `exit`, `summary`, `control`), the verdict, the
symbol and playbook if any, the agent it belongs to, one plain sentence of reason, and the numbers
behind it. The Today screen's "What the agents said" and the reports read it. A setup is written as "a
match, not yet a trade" until it has passed every step.

## Replays

A recorded session (the Screener's kept sessions, or the 60-session validation download) can be
played through the same loop, minute by minute: Today > "Replay a recorded day", or
`POST /api/v1/orchestrator/replays`. A replay's decisions carry `mode = 'replay'` and the run's id,
are timed in the session's own clock, and never count as a real day. A replay runs the playbooks
whatever their switch says, with no kill switch to consult; its trades carry the same run id.

## The parts it uses

- Setups, entry timer, exit plan, Time Machine, budget and the day-trading risk budget:
  `backend/src/engine/daytrade/`, ported from day-trader-skill
  (`docs/licenses/day-trader-skill.md`).
- Bars: the minute Screener live, or a kept session for a replay. The Screener runs whenever the
  orchestrator is on (as well as with its own switch, `screener_minute`), with a broker connected;
  started mid-day it loads the day's official minute candles so far, the indices' too. Its own
  sampling cannot make the bar of the minute it starts in (9:15 on a normal day), so that minute is
  read back from the official candles once it is over, by about 9:18 on a normal day; the stocks
  are chosen only after that. An opening range with a
  bar missing is noted ("only 2 of the 3 five-minute bars ...") and never traded. A
  breakout it finds that way, seen more than two minutes after its bar closed, is noted ("seen
  only at ...") and not traded. The playbooks switched on mid-day start trading at the next minute.
- The safety layer stays above it: every paper entry and exit on a real day goes through
  `orchestration/risk_gate.py`.

## Not adopted, and why

- VectorBT, LEAN, NautilusTrader: the app has its own vectorised engine and cost model.
- OpenAlgo: the Zerodha and Upstox adapters already exist.
- FinRL, Qlib, FinGPT, MLflow: heavy dependencies against the fast-CI goal. Candidates for later.
