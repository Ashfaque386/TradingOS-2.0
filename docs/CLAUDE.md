# TradingOS 2.0: rules and conventions

What does not change from one piece of work to the next. How the app works today is in
[architecture/orchestrator.md](architecture/orchestrator.md); the other documents are listed in
[README.md](README.md). The dated build diary that used to follow was taken out of the repository on
24 December 2026 (`git show 7f7045e:docs/CLAUDE.md` still shows it).

## What this project is

A self-hosted, single-operator trading system for Indian equity and F&O (NSE). Through the trading day
one loop, the orchestrator, picks stocks, finds setups with fixed playbooks, sizes them, checks them
against the risk limits and trades them on paper, or live once the go-live gate has been passed. The
30 agents write words beside those decisions: news, notes, reports, answers. They never make one.

## Non-negotiable rules — never violate these regardless of what a feature request seems to imply

1. **No live order reaches the broker around the deterministic safety layer.** It has these parts, and no change may weaken one:
   - **Going live takes a passed gate and a sign-off.** "Trade on" = live is refused until the Go-Live Gate has passed on the orchestrator's own record and the sign-off, good for seven days, is approved: by someone other than the person who asked, unless **Ask a second person** (below) is off.
   - **A live entry waits for a person's yes that names it**, on the Today screen, and expires without one. The one exception is **live autonomy** (`orchestrator_live_autonomy`): off by default, changed only by an administrator, and audited; on, the orchestrator approves its own entries. An exit never waits for a person: it goes with its entry's yes.
   - **Every order passes the same checks in the same fixed order, whoever or whatever approved it.** The risk gate runs in live mode before the ticket is made (the live **Kill Switch** first, then the **Compliance Checker**, the **Naked-Options Scanner** and the **Correlation Constraint**). Right before the broker come the ticket's own checks (unchanged since the yes, still in time, a fresh quote, the price, the margin), then the Kill Switch and the Compliance Checker again. All of it is plain Python, never an LLM's judgement.
   - **The money limits hold every trade's size**: the capital, the most a trade and a day may lose, and the largest position (never over its own ceiling, 25% of the capital unless a person changes that limit too). Each changes only by a change that is asked for, approved by someone else (unless **Ask a second person** is off) and put in force, all three in the audit log.
   - **Ask a second person** (`second_person`, Settings > Security): on by default, changed only by an administrator, and audited. Off, for an operator on their own, the person who asked may also approve. It loosens those two approvals and nothing else: never the gate, a check on an order, or the audit log.

   No exceptions, no bypass path: no agent, scheduled job, person's yes or live autonomy may submit a live order around any of these checks, and no orchestration change may create a way to. The mechanics are under "Live mode" and "Safety before live" in [architecture/orchestrator.md](architecture/orchestrator.md).
2. **The safety layer sits above the agents, never inside them.** Kill Switch, Compliance Checker, Naked-Options Scanner, Correlation Constraint, and the Go-Live Gate are deterministic Python, not LLM-judged, and no orchestration change may create a path around them.
3. **Heartbeat and any proactive/background agent behavior is read-only.** It may raise alerts and open tasks; it must have no reference to order-placement or risk-limit-mutation functions in its execution context — not just a permission check, an actual absence of the capability.
4. **No MFA.** Auth is password + JWT (15-min access / 7-day rotating refresh) + RBAC only. Don't add TOTP/MFA scaffolding even if a library makes it convenient.
5. **Skills are internal-only.** No dynamic loading of unreviewed/third-party code as an agent "skill." Every skill ships in this repo and is reviewed like any other code change.
6. **No generated code runs.** (Was: strategy code execution is sandboxed.) Since 2026-12-15 (one pipeline, stage D) no LLM-generated code is executed at all: the strategy-code pipeline and its sandbox were deleted, and the agents write words only. Should generated code ever come back, it runs only inside a sandbox with no raw filesystem, network or shell access (Build Spec §9).
7. **Every mutation is audited.** Any state-changing action — including Agent Gateway config changes — writes an append-only audit-log row. If you add a new mutating endpoint, add its audit entry in the same PR/commit, not later.
8. **Migrations are additive.** Never write a destructive schema change into `upgrade()`; it belongs in `downgrade()` only. **One exception, at the operator's request:** `f3b9d7e1a2c4` (2026-12-15, one pipeline, stage D) drops the older pipeline's 27 tables after a fresh base backup, a `pg_dump` of exactly those tables (`backups/retired-tables-<date>.sql`) and a restore drill of that dump; its `downgrade()` recreates them empty. Any further exception needs the same: the operator asks, and backup, dump and drill come first.

Rule 1 was reworded on 25 December 2026, at the operator's request, to say how the orchestrator sends
live orders, and to let an operator on their own do without a second person. Its earlier wording
described the per-strategy switch and order path that were retired with the older pipeline on
15 December (`git show 1a2681d:docs/CLAUDE.md`).

## Technical decisions

| Decision | Value |
|---|---|
| Backend | Python 3.12, FastAPI, Uvicorn |
| Trading loop | `backend/src/orchestrator/`: deterministic Python. The agents write words through the LLM router |
| Frontend | Next.js, TypeScript, Tailwind, in `frontend/` |
| Database | PostgreSQL 16 |
| Data lake | DuckDB and Parquet |
| Agent memory | Qdrant, with an embedding model built into the image as the backup for the chosen one |
| Pub/sub | Redis 7 |
| Secrets | An encrypted store on the machine (one key, `SECRETS_ENCRYPTION_KEY`) |
| Deployment | One container (the root `Dockerfile`, under supervisord), run by Docker Compose, self-hosted |
| Brokers | Zerodha Kite Connect first, Upstox second |

## Where things are

```
frontend/
  app/          the routes
  features/     one folder per part of the app: today, trades, markets, strategy, agents, system, settings
  components/   ui (buttons, fields, tables) and shell (the frame around every page, sign-in)
  lib/          logic with no screen in it; lib/api is the only code that talks to the backend
  styles/       colours and shared styles
  e2e/          browser tests, and *-logic.spec.ts tests that need no browser
backend/
  src/orchestrator/   the trading day     src/engine/     indicators, backtests, risk, the Screener
  src/orchestration/  scheduled jobs, approvals, risk gate and limits
  src/agents/  src/gateway/   the agents and their config     src/brokers/  src/data/  src/memory/
  src/api/  src/models/  src/security/  src/audit/  src/observability/  src/notifications/
  alembic/  tests/  scripts/
config/         the agent config and the holiday file; the running app reads and writes this folder
deploy/         what the container runs, the optional compose add-ons, the test image
docs/  scripts/
```

Import every model in `backend/src/models/__init__.py`: a missing one is invisible to Alembic.

## Working conventions

- Type hints everywhere; Pydantic models for every API request and response and for the agent config.
- `pytest` for the backend. A risk-critical module is not done until it has unit tests and is on the
  mutation-testing list (`backend/pyproject.toml`).
- Alembic for every schema change; no manual SQL against a database that matters.
- `ruff check`, `ruff format`, `mypy` and `bandit` pass before a commit.
- Structured logs (`structlog`), with a correlation id from the HTTP request to the order.
- A new API route needs a role policy, a caller in `frontend/lib/api`, and an audit entry if it changes
  anything. Tests fail without them.
- Generated files are never edited by hand: `backend/scripts/export_permissions.py` and
  `frontend/scripts/export-screener-method.mjs` write them.
- Colours and text sizes come from `frontend/styles/themes.css` only, so every theme recolours every page;
  nothing is smaller than 12 px. A page is added to `frontend/lib/nav.ts`, and an address that moves goes in
  `frontend/lib/old-addresses.json`. Tests fail without them.
- Values an operator changes belong in Settings, not in `.env`.
- Never commit a secret, or a file with real trades in it: the repository is public.

## Testing

Everything CI runs also runs in one container, against a copy of the checkout and a throwaway database:

```
docker build -f deploy/test/Dockerfile -t tradingos-2.0-test .
docker run --rm -v "$PWD:/src:ro" tradingos-2.0-test backend -n 4     # or: lint, web, e2e, mutation <module>
```

Work counts as done once it has also been checked on the real local stack (`node scripts/docker-up.js -d`),
rebuilt only with the market shut and no trade open. A custom LLM on this machine (Ollama, LM Studio) is
reached from the container at `http://host.docker.internal:<port>`, not `localhost`.
