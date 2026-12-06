#!/usr/bin/env bash
# Starts (or stops) the local stack the browser specs run against, set up as CI's e2e job sets it
# up (.github/workflows/ci.yml, job "Frontend E2E (Playwright)"; e2e/README.md "Running locally").
#
#   scripts/e2e-stack.sh up      migrate, seed the fixture users and the dead pipeline run, start the
#                                backend on :8000 and the frontend on :3010, wait until both answer
#   scripts/e2e-stack.sh down    stop both and delete this stack's own secrets folder
#   scripts/e2e-stack.sh status  say whether each is answering
#
# Then, from the repository root: npx playwright test (or one file: npx playwright test e2e/x.spec.ts)
#
# It needs Postgres (a `tradingos` role and database) and Redis running on this machine, and
# backend/.venv and node_modules installed. It writes fixture users whose passwords are in this
# repository, so it refuses any database that is not on this machine.
#
# Every encrypted store (broker credentials, LLM keys, notification channels) goes to its own folder,
# backend/secrets/e2e/, with a key made fresh for each start. A file left by an earlier start with
# another key cannot break this one, `down` deletes only that folder, and the default store files
# under backend/secrets/ (which pytest and a normal backend use) are never written or removed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
DATABASE_URL="${E2E_DATABASE_URL:-postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos}"
LOG_DIR="${E2E_LOG_DIR:-${TMPDIR:-/tmp}/tradingos-e2e}"
SECRETS_DIR="secrets/e2e"  # relative to backend/, where the backend runs
API_PORT=8000
WEB_PORT=3010
# The run pipeline-abandoned.spec.ts expects the backend's startup sweep to have ended (ci.yml).
DEAD_RUN_ID="00000000-0000-4000-8000-0000000000e2"

die() { echo "e2e-stack: $*" >&2; exit 1; }
answers() { curl -sf -o /dev/null "$1"; }

check_database_is_local() {
  case "$DATABASE_URL" in
    *@localhost:*|*@localhost/*|*@127.0.0.1:*|*@127.0.0.1/*) ;;
    *) die "refusing: E2E_DATABASE_URL must point at this machine (localhost), not $(echo "$DATABASE_URL" | sed 's#//[^@]*@#//***@#')" ;;
  esac
}

stop_pid() {
  local file="$LOG_DIR/$1.pid"
  if [[ -f "$file" ]]; then
    kill "$(cat "$file")" 2>/dev/null || true
    rm -f "$file"
  fi
}

wait_for() {  # url, name, seconds, log
  for _ in $(seq 1 "$3"); do
    answers "$1" && { echo "$2 is up: $1"; return 0; }
    sleep 1
  done
  echo "$2 did not answer within $3 s; the last lines of $4:" >&2
  tail -20 "$4" >&2
  return 1
}

up() {
  check_database_is_local
  [[ -x "$BACKEND/.venv/bin/python" ]] || die "backend/.venv is missing (see backend/README.md)"
  [[ -d "$ROOT/node_modules" ]] || die "node_modules is missing (pnpm install)"
  answers "http://localhost:$API_PORT/health" && die "something already answers on :$API_PORT (scripts/e2e-stack.sh down?)"
  answers "http://localhost:$WEB_PORT" && die "something already answers on :$WEB_PORT (scripts/e2e-stack.sh down?)"
  mkdir -p "$LOG_DIR"

  cd "$BACKEND"
  rm -rf "$SECRETS_DIR" && mkdir -p "$SECRETS_DIR"
  export DATABASE_URL
  export JWT_SECRET_KEY=dev-only-secret-do-not-use-in-production
  echo "Migrating the database to head"
  .venv/bin/python -m alembic upgrade head >"$LOG_DIR/migrate.log" 2>&1 || { tail -20 "$LOG_DIR/migrate.log" >&2; die "migration failed"; }
  echo "Seeding the fixture users and the dead pipeline run"
  TRADINGOS_E2E_SEED=1 .venv/bin/python scripts/seed_e2e_users.py >"$LOG_DIR/seed.log" 2>&1
  .venv/bin/python scripts/seed_e2e_pipeline_run.py --run-id "$DEAD_RUN_ID" \
    --objective "E2E run left behind by a dead process" >>"$LOG_DIR/seed.log" 2>&1

  # The values CI's "Start backend" step sets, and why, are commented there.
  SECRETS_ENCRYPTION_KEY="$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" \
  SECRETS_STORE_PATH="$SECRETS_DIR/broker_credentials.enc" \
  LLM_PROVIDER_CREDENTIALS_STORE_PATH="$SECRETS_DIR/llm_provider_credentials.enc" \
  NOTIFICATION_CHANNEL_STORE_PATH="$SECRETS_DIR/notification_channels.enc" \
  CORS_ORIGINS="http://localhost:$WEB_PORT" \
  AGENT_GATEWAY_CONFIG_PATH=../config/tradingos.config.json \
  NSE_HOLIDAYS_PATH=../config/nse_holidays.json \
  API_RATE_LIMIT_PER_MINUTE=100000 \
  LOGIN_RATE_LIMIT_PER_MINUTE=100000 \
  PAPER_TRADING_SYNTHETIC=true \
  COMPANY_DATA_FETCH=off \
  FO_UNIVERSE_FETCH=off \
    nohup .venv/bin/python -m uvicorn src.main:app --host 127.0.0.1 --port "$API_PORT" \
    >"$LOG_DIR/backend.log" 2>&1 &
  echo $! >"$LOG_DIR/backend.pid"

  cd "$ROOT"
  PORT="$WEB_PORT" NEXT_PUBLIC_API_URL="http://localhost:$API_PORT" \
    nohup node_modules/.bin/next dev >"$LOG_DIR/frontend.log" 2>&1 &
  echo $! >"$LOG_DIR/frontend.pid"

  wait_for "http://localhost:$API_PORT/health" backend 60 "$LOG_DIR/backend.log" || { down; exit 1; }
  wait_for "http://localhost:$WEB_PORT/login" frontend 120 "$LOG_DIR/frontend.log" || { down; exit 1; }
  echo "Logs: $LOG_DIR. Run the specs from $ROOT: npx playwright test"
}

down() {
  stop_pid backend
  stop_pid frontend
  rm -rf "${BACKEND:?}/$SECRETS_DIR"
  echo "Stopped; removed backend/$SECRETS_DIR"
}

status() {
  answers "http://localhost:$API_PORT/health" && echo "backend: up" || echo "backend: down"
  answers "http://localhost:$WEB_PORT/login" && echo "frontend: up" || echo "frontend: down"
}

case "${1:-up}" in
  up) up ;;
  down) down ;;
  status) status ;;
  *) die "usage: scripts/e2e-stack.sh [up|down|status]" ;;
esac
