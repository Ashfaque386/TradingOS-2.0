# End-to-end Playwright suite

Build Spec §21-22 hardening pass: a real Playwright suite driving the
actual Next.js frontend against the actual FastAPI backend, real
Postgres, and real Redis -- no mocked network responses. It began with four
flows named in that pass and has grown since:

- `kill-switch.spec.ts` -- a real drawdown tripping the paper kill
  switch, and a RiskManager/SystemAdministrator resetting it from the
  Today screen (PortfolioManager sees the tripped state but no reset
  control it isn't RBAC-permitted to use).
- `agent-gateway-hot-reload.spec.ts` -- hand-editing
  `config/tradingos.config.json` with intentionally invalid JSON5 and
  confirming the app rejects it and keeps running on the last-known-good
  config, exactly as that file's own top-of-file comment promises an
  operator.
- `session-resilience.spec.ts` -- a signed-in session surviving the session
  check failing with no response at all or answering 429/503 (no sign-out), an
  unreachable server showing a retry screen that recovers without a new login,
  and a genuinely rejected session still going to the login screen.
- `agent-memory.spec.ts` -- the Agent memory panel. With no Qdrant server or
  embedding provider (CI's situation) it reports itself unavailable with the
  backend's own reason; an admin can save, reload and reset the embedding
  choice, which is stored in the database; only an admin sees that form. Two
  further tests -- add/search/delete a memory and the role limits -- run only when
  memory is actually online and are skipped otherwise (see "Memory-online tests"
  below).
- `broker-quotes-logic.spec.ts` -- the wording of a broker's refused-quote line. No browser or backend.
- `paged-lists.spec.ts` -- the instrument master read a page at a time with the total (130 equities and 120 option contracts
  written by `scripts/seed_e2e_instruments.py`).
- `register.spec.ts` -- the page that makes the first account, against stubbed answers (the real database always has accounts): a
  bad entry is named before anything is sent, the account is created then signed in, a refusal or a taken address or too many
  attempts or a server fault or an unreachable server each say what happened.
- `chat-settings-logic.spec.ts` -- a chat title's rule, the provider choices and their marks, the export file name, the Settings
  address. No browser or backend.
- `settings-logic.spec.ts`, `calendars-logic.spec.ts`, `operating-values-logic.spec.ts` -- the words and checks of the Settings
  pages: a risk limit, a broker's sign-in, the two calendars, how a value is shown and typed. No browser or backend.
- `settings-pages.spec.ts` -- a page of Settings by its menu, the find box, a phone's list and an address from before the pages
  were split; the theme cards; and removing a broker's or an AI provider's key asking first (the keys are stated by stubbed
  routes, so none is touched).
- `settings-values.spec.ts` -- the settings themselves: a number saved only when it is entered, a choice at the click, undo, the
  way back to the app's own value, what risks money asking first, and another role reading only.
- `settings-calendars.spec.ts` -- holidays, special sessions and economic dates added, changed, taken out and put back by hand.
  The backend calls no site here; what the daily check reads is in the backend's own tests.
- `scheduled-jobs.spec.ts` -- a schedule edited in System saying it is kept, and the restore. (That a restart applies it is
  in the backend tests: this run cannot restart the app.)
- `gateway-logic.spec.ts` -- what a lost race says, which skills may still be granted, how a saved change and a narration are
  put in words. No browser or backend.
- `gateway-edits.spec.ts` -- edits of the gateway config in Agents and Settings against a real backend: a lost race in Agents, the LLM order and the raw editor (arranged by making the other editor's change when the page's request is sent), one
  version per save, who the audit names, skills chosen from the shipped set, the narration.
- `analysis-logic.spec.ts` -- the indicator parameters' bounds and wording, the Markets > Analysis address, the holiday wording, calendar
  days and India's date, the Markdown reader, the investor-report period rules, the Portfolio figures. No browser or backend.
- `analysis-pages.spec.ts` -- Markets > Analysis against a real backend: the address, the holiday calendar, the indicator periods, the
  lake's lag and the provider health (the last two stated by stubbed routes where the database cannot arrange them). It seeds a
  share's recent bars with `scripts/seed_e2e_recent_bars.py`.
- `audit-logic.spec.ts` -- what the Audit page decides: India time to UTC, the request and the address for each filter,
  page windows, the wording of a verification, an actor's action shares. No browser or backend.
- `audit.spec.ts` -- the audit log against a real backend: paging to the last entry, server-side filters, a link that
  opens it narrowed, an entity's trace, an actor's summary, filtered exports, the verification result. It signs in many
  times and creates an account to have entries of its own to look for.
- `csp-logic.spec.ts`, `users-logic.spec.ts` -- the Content-Security-Policy builder and the wording of Settings > Users.
  No browser or backend.
- `access-control.spec.ts` -- closed registration, accounts made by an administrator, the lock after wrong passwords and
  its unlock, WebSocket tickets, the API headers and the absent docs. It creates accounts with unique emails.
- `csp.spec.ts` -- every page loaded under the Content-Security-Policy with a listener for violations.
- `backups-logic.spec.ts` -- the wording of Settings > Backups (sizes, ages, the one line per
  kind of backup, what a row holds). No browser or backend.
- `backups.spec.ts` -- the same section against the real backend: nothing backed up yet, **Back up now** making
  a real `pg_dump` and manifest (so `pg_dump` must be installed, as CI's `postgresql-client-16` step does), an
  unfinished dump shown as such, old ones deleted while the newest three stay, and the page refused to other
  roles. It empties `backend/backups`
  first and afterwards.
- `engine-alerts-logic.spec.ts` -- the wording of the engine-alert panel, the top-bar
  count and the line in Settings > Alerts. No browser or backend.
- `engine-alerts.spec.ts` -- what the trading engine needed a person for: the
  panel on System (open and cleared alerts), the count in the top bar that
  leads to it, an auditor reading it, and what Settings > Alerts says about who is told. `backend/scripts/seed_e2e_engine_alerts.py` writes the
  episodes the broker check, the engine and Alertmanager would have left.

- `nav-logic.spec.ts`, `api-use-logic.spec.ts` -- every page is in the menu once, every address used before the pages were
  regrouped still opens the right one, and every server call the app has is still made by a screen. No browser or backend.
- `colours-logic.spec.ts`, `theme-logic.spec.ts` -- the four themes' colours against each other (contrast, the same names in
  each), no colour written outside `styles/themes.css`, no text under 12 px. No browser or backend.
- `theme.spec.ts` -- picking a theme, the saved one there before the first paint, every theme recolouring the whole page.
- `layout.spec.ts`, `contrast.spec.ts`, `contrast-graphics.spec.ts` -- every page of `pages.ts` (taken from the menu) at six widths
  and in all four themes.

## Why not `docker compose up`

The suite runs against services started directly (below), not through
`docker compose up`. It was first written in a sandbox with no reachable Docker
daemon (the same constraint `src/engine/sandbox/factory.py`'s gVisor fallback
documents elsewhere); CI's browser job (`.github/workflows/e2e.yml`, the smoke set on every push and every spec nightly) starts the
same services directly on the runner, and doing it by hand needs no image
build.

## Running locally

With Postgres (a `tradingos` role and database) and Redis running, one command does steps 1 and 3-5
below as CI does, with every variable CI sets:

```
scripts/e2e-stack.sh up      # from the repository root: migrate, seed, start the backend (:8000) and frontend (:3010)
cd frontend && npx playwright test    # or one file: npx playwright test e2e/screener.spec.ts
scripts/e2e-stack.sh down    # stop both
```

It refuses a database that is not on this machine. Its encrypted stores (broker credentials, LLM keys,
notification channels) live in `backend/secrets/e2e/` with a key made at each start, and `down`
deletes that folder, so a file left by an earlier run with another key cannot break the next one,
and the default store files under `backend/secrets/` are never written. Logs are in
`$TMPDIR/tradingos-e2e` (`E2E_LOG_DIR` to change).

By hand, you need, running locally (not via Docker):

1. **Postgres** with a `tradingos` database and a `tradingos` role
   (`postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos`),
   migrated to head:
   ```
   cd backend && DATABASE_URL=postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos \
     .venv/bin/python -m alembic upgrade head
   ```
2. **Redis** on the default port (`redis-server`).
3. **The backend**, on port 8000 (`live-autonomy.spec.ts` saves its own
   fixture Zerodha credentials via the real API mid-test, never real ones
   -- see `backend/scripts/seed_e2e_users.py`'s own docstring for why this
   pattern is fixture setup, not a production credential-bootstrap path):
   ```
   cd backend
   DATABASE_URL=postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos \
   JWT_SECRET_KEY=dev-only-secret-do-not-use-in-production \
   CORS_ORIGINS=http://localhost:3010 \
   AGENT_GATEWAY_CONFIG_PATH=../config/tradingos.config.json \
   NSE_HOLIDAYS_PATH=../config/nse_holidays.json \
   SECRETS_ENCRYPTION_KEY=<output of: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"> \
   SECRETS_STORE_PATH=secrets/e2e_broker_credentials.enc \
   API_RATE_LIMIT_PER_MINUTE=100000 \
   LOGIN_RATE_LIMIT_PER_MINUTE=100000 \
   PAPER_TRADING_SYNTHETIC=true \
     .venv/bin/python -m uvicorn src.main:app --host 0.0.0.0 --port 8000
   ```
   `PAPER_TRADING_SYNTHETIC=true` is test-only: paper and live trading normally refuse to run
   on generated prices or history for a symbol, and these specs use demo symbols.
4. **The frontend**, on port 3010 (matches `playwright.config.ts`'s
   default `baseURL`; override with `E2E_BASE_URL` if you use a different
   port):
   ```
   cd frontend && PORT=3010 pnpm dev
   ```
5. **Fixture users**, once, into the **test** database only (the script refuses unless
   `TRADINGOS_E2E_SEED=1`; never set it against a real deployment, where it would create
   administrator accounts whose passwords are in this repository):
   ```
   cd backend && DATABASE_URL=postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos \
     JWT_SECRET_KEY=dev-only-secret-do-not-use-in-production TRADINGOS_E2E_SEED=1 \
     .venv/bin/python scripts/seed_e2e_users.py
   ```
Then, from `frontend/`:

```
npx playwright test
```

`backend/scripts/seed_e2e_screener.py` is called by `screener.spec.ts` (with `TRADINGOS_E2E_SEED=1`):
it lists six made-up `E2E…` stocks and runs the Screener's own after-the-close code on formula
candles, leaving a past session's final board (not live) in the test database and lake, and removes
all of it again after the file. Fixture data, never market data.

## Memory-online tests

Two tests in `agent-memory.spec.ts` -- add/search/delete a memory and the role
limits -- run only when memory is actually online, and skip otherwise. CI's
stack has no Qdrant server and no embedding provider, so CI never runs them;
run them by hand. Start a Qdrant server, make an embedding provider reachable,
and add these to the backend's environment (step 3 above):

```
QDRANT_URL=http://localhost:6333
MEMORY_EMBEDDING_PROVIDER=ollama
MEMORY_EMBEDDING_MODEL=nomic-embed-text      # ollama pull nomic-embed-text first
OLLAMA_BASE_URL=http://localhost:11434       # wherever that Ollama is reachable from the backend
```

e.g. `docker run -d -p 6333:6333 qdrant/qdrant:v1.19.2`. Use a **throwaway**
Qdrant: `agent-memory.spec.ts` writes (and deletes) test memories in whatever
Qdrant the backend points at. With memory online the pipeline specs also read
from it (they recall lessons) but a normal run records nothing -- only generated
code that fails validation is ever remembered -- so they leave it as they found it.
(An embedding choice saved from the panel overrides these two variables --
`agent-memory.spec.ts` saves and resets one -- so run against a database that
has none saved if you want the environment values to be what's tested.)
