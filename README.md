# TradingOS 2.0

A self-hosted trading system for Indian stocks and F&O (NSE), for one operator. Through the trading day one
loop picks the stocks, finds setups with three fixed playbooks, works out the odds and the size, checks each
trade against the risk limits and trades it on paper, or live once a go-live gate has been passed. Every
decision is plain code and is written down with its reason. Thirty AI agents write words beside those
decisions (news, notes, reports, answers). They never make one.

> **Status.** Everything below is built, tested and running on paper with real broker prices. No live order has
> been sent yet. Follow [the first-session guide](docs/runbooks/first-session.md) before connecting real money.
> Nothing here is investment advice.

## What is in it

| Section | What it is for |
|---|---|
| **Today** | The trading day as it happens: where the session is, the money, the stocks watched, each setup and why it was or was not traded, what the agents said, live orders waiting for a yes, and a recorded day played again |
| **Trades** | The journal (profit after costs, calendar, equity curve, each trade with its chart and the decisions behind it), the portfolio, your own trades, the weekly and monthly reports |
| **Markets** | The Screener's boards (each minute the F&O stocks ranked on order blocks, structure, liquidity and strength), the market overview, one page a stock (chart, indicators, option chain, results) and [how every figure is worked out](docs/screener/screener-method.md) |
| **Strategy** | The three playbooks and their record, what fits your money, the evening research (fixed steps and the AI's own ideas, inside ranges you set) that proposes a change only when it did better on days it never saw, and backtests on recorded sessions |
| **Agents** | Who worked today and on what, a chat with the desk in front of it, their memory, their setup |
| **System** | What needs a person, the daily jobs, the data the app downloads, the go-live checklist and sign-off, the audit log |
| **Settings** | Twelve short pages: trading desk, risk limits, the calendars, F&O stocks, Screener, brokers, AI models, alerts, users, security, backups. "Find a setting" searches them all |

How the trading day runs, step by step: [docs/architecture/orchestrator.md](docs/architecture/orchestrator.md).

### What keeps it safe

- **Off by default.** A fresh install trades nothing. "Run the trading day" and "Trade the playbooks" are two
  switches, and "Trade on" starts at paper.
- **Real prices or none.** With no broker connected, or a stale quote, it says so and does not trade. It never
  makes a price up (`PAPER_TRADING_SYNTHETIC=true` is for demos and tests only).
- **A gate before live.** "Live" is refused until the app's own record passes: 30 closed paper trades, 21 days,
  a win rate near the research's, ten clean dry-run days, and a second person's sign-off (yours, if you run it
  alone and have said so in Settings). Each live entry then waits for a yes that names it.
- **Checks above the agents.** The kill switches, the compliance check, the money limits and the correlation limit are
  plain code, run before every order.
- **An audit log** nobody can rewrite: each entry is chained to the one before, with a separate archive.

## Running it

Docker is the supported way. The whole app is **one container**, `TradingOS-2.0`, built from the root
`Dockerfile`: the web app, the API, Postgres, Redis, Qdrant (agent memory) and nginx
(`docker exec TradingOS-2.0 supervisorctl status` lists them).

```bash
cp .env.example .env           # then set SECRETS_ENCRYPTION_KEY, see below
node scripts/docker-up.js -d   # without Node, on Windows: scripts\docker-up.cmd -d --build
```

Open <http://localhost:3000> and register. **The first person to register becomes the administrator**, so do
it before anyone else can reach the port. Registration then closes; the administrator adds others in
Settings > Users.

**Set one key first.** Broker, AI-model and alert credentials are encrypted with `SECRETS_ENCRYPTION_KEY`
from `.env`; without it those three pages cannot save anything. Make one, and keep a copy off this machine:
no backup contains it, and without it the saved credentials cannot be read.

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

**Then, in Settings:**

1. **Brokers:** Zerodha, Upstox or both. Their sign-in ends around 06:00 IST every day, so sign in again each
   trading morning; a reminder is sent to your alert channels.
2. **Alerts:** a Telegram, Discord or Slack channel, and what it is told. "Something in the app needs you" covers a
   stopped price feed, an exit that could not be made, a refused broker sign-in, a late backup. If the whole app is
   down it cannot send anything.
3. **AI models** (optional): a key, or Ollama on this computer. Without one the desk trades just the same and the
   agents write nothing.
4. **Trading desk:** switch the trading day on, and the playbooks when you want paper trades.

### Ports and addresses

The web app is on **3000** and the API on **8000**, on this machine only. If one is taken, `docker-up` moves it to
the next free port. For another device put the HTTPS proxy in front first: [docs/runbooks/tls-proxy.md](docs/runbooks/tls-proxy.md).
What the container needs before the app is up is in [`.env.example`](.env.example); everything an operator changes
is in Settings.

### When something is in the way

- **A virus scanner or proxy that intercepts HTTPS:** put its root certificate at `.local/extra-ca.pem` (ignored by
  git); the build and the app both use it.
- **Norton** has quarantined `docker-up.cmd` once, because it starts PowerShell with `-ExecutionPolicy Bypass`.
  Restore it, or use `node scripts/docker-up.js -d`.
- **Rebuilding** signs everyone out once and keeps all data.

### Where the data is, and backups

Everything the app writes is on Docker volumes named `tradingos-2.0_…`, so a rebuild keeps it: the database, its log
archive, the agents' memory, the encrypted credentials, the price history, the audit archive and the backups. The
agent setup and the holiday file are in `config/`.

The database is backed up every night at 22:45 IST and can be restored to last night
([guide](docs/runbooks/postgres-restore.md)) or to any moment since the oldest base backup
([guide](docs/runbooks/pitr-restore.md)). Settings > Backups lists them, makes one now and deletes old ones, never the
newest three. They are on the same machine as the database: leave "Copy backups to OneDrive" on, or copy them
elsewhere yourself. A backup holds the sign-in keys in plain text, so look after a copy as you would the keys.

### A published image

The nightly CI run publishes `ghcr.io/ashfaque386/tradingos-2.0-app` once the whole browser suite has passed. It serves
the web app and the API from one address on `$PORT` (8080). How to run it, and which volumes to attach:
[deploy/README.md](deploy/README.md).

## Developing and testing

```bash
cd frontend && pnpm install && pnpm dev       # the web app on :3000, against an API on :8000
cd frontend && pnpm typecheck && pnpm lint && pnpm test:logic
cd backend && pytest -q                       # about 3,000 tests; needs Postgres and Redis
```

Everything CI runs also runs in one container, against a copy of the checkout and a throwaway database, one job at a
time:

```bash
docker build -f deploy/test/Dockerfile -t tradingos-2.0-test .
docker run --rm -v "$PWD:/src:ro" tradingos-2.0-test backend -n 4     # or: lint, web, e2e, mutation <module>
```

CI (`.github/workflows/ci.yml`) runs only what a change can affect. A nightly run does the whole browser suite, the
mutation tests of the safety checks, and a look at whether NSE's, RBI's and MOSPI's files still read as expected.
[`frontend/e2e/README.md`](frontend/e2e/README.md) describes the browser tests.

A test that writes data on a fixed date and reads a window from "today" stops passing when the calendar moves on.
Place such data relative to today, or pass in a clock.

## Where things are written down

- [`docs/CLAUDE.md`](docs/CLAUDE.md): the rules that never bend, the decisions and the conventions. **Start here to change the code.**
- [`docs/README.md`](docs/README.md): every document, and where the older ones went.

| Folder | What is in it |
|---|---|
| `frontend/` | The web app (Next.js). `app/` holds the routes, `features/` the screens by section, `components/` the shared parts, `lib/` the logic, `styles/` the colours, `e2e/` the browser tests |
| `backend/` | The API, the trading loop, the agents, the database migrations and their tests |
| `config/` | The agent setup and the holiday file, which the running app reads and writes |
| `deploy/` | What the container runs, the optional add-ons and the test image |
| `docs/` | Rules, architecture, the Screener's method, step-by-step guides |
| `scripts/` | Starting the app, and the checks to run before a push |
