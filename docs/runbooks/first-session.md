# First session on real data, and what comes before real money

A walk through one NSE session with your own broker accounts, in order: what to look at, what a good result is, and
what to write down. **Everything in Parts 0 to 4 is on paper: no order is sent to a broker.** Parts 5 and 6 are what has
to be true before the first live order, and how to take it slowly.

How each step of the day works is in [the orchestrator's page](../architecture/orchestrator.md).

## What you need

| | |
|---|---|
| A trading day | Monday to Friday, not an NSE holiday (Settings > NSE calendar). Start by 08:30 IST; come back at about 15:50. |
| A broker | Zerodha (a Kite Connect app's key and secret) or Upstox (key, secret, and the redirect address registered on the app). Both is better: the second is what one price is compared with. |
| Optional | an AI model (a key, or Ollama on this computer) and a Telegram, Discord or Slack bot. |
| The machine | Docker running with at least 8 GiB, and the laptop kept awake from about 07:15 to 19:30. |

Fill in **Record**, at the end, as you go.

## Part 0: the app runs the current code

From the repository folder:

```bash
git log -1 --format='%h %cI' -- backend frontend deploy
docker image inspect tradingos-2.0:latest --format '{{.Created}}'
docker exec TradingOS-2.0 python -m alembic current
docker exec TradingOS-2.0 supervisorctl status
```

The image has to be **newer** than the commit (the commit's time is IST, the image's is UTC, 5 hours 30 minutes behind),
the third command prints `(head)`, and the last lists six programs, all `RUNNING`.

If it is older, rebuild. Do it with the market shut, no trade open and no research study running:

1. Settings > Backups > **Back up now**, and see the new one in the list.
2. Be sure a copy of `SECRETS_ENCRYPTION_KEY` (in `.env`) is somewhere other than this machine.
3. `node scripts/docker-up.js -d`. If port 8000 is taken it moves the API to the next free one by itself.

Data is kept. Everyone is signed in again afterwards.

**If the sign-in page offers "Create the first account", stop:** that means the database is empty, which is a
[restore](postgres-restore.md), not a first run.

## Part 1: before the open

1. **Settings > Brokers.** Enter the key and secret (the page never shows them again), check that the redirect address
   shown is the one registered with the broker, then **Sign in**. The sign-in ends around 06:00 IST every day, so this is
   done each trading morning.
2. **Settings > AI models** (optional). **Ask it something** on each one you rely on. Ollama on this computer is
   `http://host.docker.internal:11434`, not `localhost`.
3. **Settings > Alerts.** Tick what the channel is told, with **Something in the app needs you** among them, and send a
   test. See it arrive.
4. **System > Health.** Nothing under what needs you that you do not understand. Under **What it does by itself** the
   morning's jobs have run: 07:30 history, 07:45 company results, 07:50 NSE's holidays, 08:05 economic dates, 08:15 the
   F&O ban list and results calendar, 08:20 the F&O list.
5. **Settings > F&O stocks** says a count and today's date; **Settings > NSE calendar** says it is up to date.
6. **Settings > Risk limits.** The capital, the most a trade and a day may lose and the largest position are what you
   mean them to be. A change needs a second person, unless you run the app alone and have turned **Ask a second
   person** off in **Settings > Security**.
7. **Settings > Trading desk.** "Trade on" says **Paper**. Switch on **Run the trading day**, and **Trade the playbooks**
   if you want paper trades today. Off, setups are noted and nothing is traded.

**Started late?** A morning job the machine slept through, or that was due before the app was started, is made up
when the app is running again and a broker is signed in. What cannot be made up is a setup that passed: a breakout
found more than two minutes late is noted and not traded.

**A broker refuses:** the message names the cause (a wrong key, an expired sign-in, a wrong redirect address). Fix that and
try once. Do not repeat a failing sign-in: brokers lock an app for it.

## Part 2: during the session (09:15 to 15:30)

| When | Where | What to look for |
|---|---|---|
| 09:15 | the strip at the top of every page | "Market open" |
| 09:16 on | Markets > Boards | the state is live and the time moves on every minute. Scores start at 09:30 |
| 09:30 | Today, **Stocks watched** | the stocks chosen for the day, each with its opening range |
| from 09:30 | Today | each setup with what became of it: traded, or not and why, in one sentence |
| a paper trade | Today, then Trades | the entry, its stop and target, the size, and costs. The price is close to what your broker's own screen showed that minute |
| an exit | Trades | profit after costs. The stop is never held back by a day limit |
| 14:45 | Today | no new entries after this |
| 15:10 | Today | every open trade is closed |

Compare three or four candles of one watched stock (Markets > Stock) with your broker's 1-minute chart.

**A quiet day is normal.** A setup is refused more often than it is taken; the reason beside each says which check stopped
it. What is not normal: no stocks chosen by 09:32, a board whose time has stopped, or an alert that a price feed has
stopped. System > Health says what is wrong and where to put it right.

**Practise the kill switch** once, on paper: Settings > Risk limits > **Practise a kill switch**, with an equity well below
the peak (80 against 100). It really trips the paper switch: a banner appears on every page and no paper trade is
taken until someone resets it with a reason. Reset it straight away. "Practise on live" trips the live switch just
as really: leave it alone during a live session unless you mean it (Part 6).

## Part 3: after the close

- **15:45** the day's report is on Trades and goes to the channels that take reports.
- **Markets > Boards** shows the final board, labelled not live.
- **After 19:00** the evening research starts and takes one to two hours: leave the machine on. Its result is on Strategy >
  Research, with what the AI asked to try. A proposal changes nothing until you approve it.
- **22:45** the database backup. If the machine is off, one is made soon after the app next starts.

## Part 4: two questions about the brokers' data

- **Upstox's own clock.** Its documentation does not say which field carries the exchange's time, so the app does not
  rely on one. With Upstox signed in, the app records its answer at 10:30 and 15:50 by itself. System > Data > **Broker
  check** lists the recordings. The field that stops near 15:30 is the exchange's.
- **Different closes.** For some stocks (INFY is one) the two brokers' daily closes differ by about 2% on many days. Broker
  check compares any stock over 400 days and names the days the difference steps, which is where one of them adjusted for
  a corporate action the other did not. Each stock's history is kept from one broker, so nothing is mixed meanwhile.

## Part 5: before real money

**System > Go live** has all three lists.

**The desk's own record** has to pass, on real prices: 30 closed paper trades, 21 days since the first, a win rate within 20
points of the latest research study's, and ten clean dry-run days in a row. For a dry run set "Trade on" to **Dry run**: each
order goes through every check against the broker and stops just before it would be sent. Then one person asks for
the sign-off and a different one approves it. It is good for seven days.

**Before the first live session** lists twelve things the app checks for itself: the two keys, the live starting capital,
both brokers signed in today, a backup from the last day and a copy off this machine, the log archive, the holidays, the kill
switches, an alert that really arrived, and that live orders wait for your yes. Each line says where to put it
right.

**Only you can do these**, the third list on that page, is what no program can do for you: register a fixed internet
address with your broker (Zerodha and Upstox take an app's orders from no other), set the live starting capital (going live is refused
without it), and sign in to the broker before 09:15 each trading day.

**Practise a restore** on real data; a backup nobody has restored is a hope:

```bash
docker exec TradingOS-2.0 python -m scripts.restore_postgres verify latest
docker exec TradingOS-2.0 python -m scripts.restore_postgres restore latest --into tradingos_check --confirm tradingos_check
docker exec TradingOS-2.0 psql -U tradingos -d postgres -c "DROP DATABASE tradingos_check"
```

It prints its own checks. Write the size and the time in the drill record of [postgres-restore.md](postgres-restore.md).
The restore to a moment has [its own drill](pitr-restore.md).

## Part 6: the first live session

1. Leave **Send live trades without asking** off. Each entry then waits for a yes that repeats its exact words, for two
   minutes, on the Today screen. An alert says what is asked. A reply in the channel approves nothing.
2. Set the capital, the most a trade may lose and the trades a day **low** in Settings: small enough that the whole day's
   worst case is an amount you can shrug at.
3. Set "Trade on" to **Live** before the open. A change during a session takes effect in the next one.
4. Live trades stocks only, bought and sold the same day. Futures and options stay on paper.
5. Watch the first entry in the broker's own app as well: the price, the quantity, and that its stop appears there as
   an order (SL-M) within seconds. An alert says "Live stop at the broker"; one that says "Live stop not at the broker"
   means the app is watching the stop itself, and needs to stay running. A stop or an exit never waits for a person.
   Do not cancel that stop, or close the trade in the broker's app, while the desk is trading it. The desk asks the
   broker what it holds before it sells, so it will not sell twice, but the stop order stays there until the desk's own
   exit is due.
6. **To stop:** set "Trade on" back to Paper for the next session. If orders must stop now, trip the live kill switch by
   hand (Settings > Risk limits > **Practise on live**, with an equity far below the peak) and close what is open in the
   broker's own app, together with each stop order still waiting there: a tripped switch holds the app's exits as well as
   its entries, and a stop left behind could open a new position.

## Record

| Item | Result |
|---|---|
| Date | |
| Zerodha and Upstox signed in (time) | |
| AI models tried (which, answered or not) | |
| A real alert arrived (channel) | |
| Morning jobs run (any missing) | |
| Stocks chosen at 09:30 | |
| Setups weighed, trades taken | |
| First paper trade: stock, time, the app's price, the broker's price, costs | |
| Candles match the broker's chart | |
| Paper kill switch practised and reset | |
| Day's report arrived | |
| Evening research ran | |
| Restore drill: size, time, result | |
| Anything that did not behave as this page says | |
