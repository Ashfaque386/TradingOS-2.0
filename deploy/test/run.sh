#!/bin/sh
# The test container's entrypoint (deploy/test/Dockerfile). Copies the checkout (/src, read-only) to
# /work, starts a throwaway Postgres and Redis, then runs one command:
#
#   backend [pytest args]      the backend suite (CI's tests/ job), e.g. `backend -n 4` or a file
#   lint                       ruff, ruff format --check, mypy src, bandit (CI's backend checks)
#   mutation <module path>     scripts/mutation_gate.py on the copy, e.g. src/engine/risk/kill_switch.py
#   web                        tsc, ESLint and the logic specs (CI's frontend job)
#   e2e [playwright args]      the browser suite against a real backend and `pnpm dev`, like e2e.yml
#   shell                      a shell with Postgres and Redis running
set -eu

cmd="${1:-backend}"
[ $# -gt 0 ] && shift

echo "[test] copying the checkout"
rsync -a --delete --exclude node_modules --exclude .next --exclude .git --exclude .venv \
    --exclude '__pycache__' --exclude test-results --exclude playwright-report /src/ /work/
mkdir -p /work/backend/config && cp -r /work/config/. /work/backend/config/

echo "[test] starting Postgres and Redis"
mkdir -p "$PGDATA" && chown postgres:postgres "$PGDATA"
su postgres -c "initdb -D $PGDATA --username=postgres --auth=trust" >/dev/null
su postgres -c "pg_ctl -D $PGDATA -o '-c listen_addresses=localhost -c fsync=off' -w -l /tmp/postgres.log start" >/dev/null
psql -q -U postgres -h localhost -c "CREATE ROLE tradingos WITH LOGIN PASSWORD 'tradingos' CREATEDB"
psql -q -U postgres -h localhost -c "CREATE DATABASE tradingos_test OWNER tradingos"
psql -q -U postgres -h localhost -c "CREATE DATABASE tradingos OWNER tradingos"
redis-server --daemonize yes --save "" --appendonly no >/dev/null

export DATABASE_URL="postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos_test"
export REDIS_URL="redis://localhost:6379/0"
export JWT_SECRET_KEY="test-secret"
export AGENT_GATEWAY_CONFIG_PATH="../config/tradingos.config.json"
export NSE_HOLIDAYS_PATH="../config/nse_holidays.json"

case "$cmd" in
    backend)
        cd /work/backend
        exec python -m pytest -q -p no:cacheprovider "$@"
        ;;
    lint)
        cd /work/backend
        status=0
        ruff check src tests scripts || status=1
        ruff format --check src tests scripts || status=1
        mypy src || status=1
        bandit -q -r src -c pyproject.toml || status=1
        exit $status
        ;;
    mutation)
        cd /work/backend
        exec python scripts/mutation_gate.py "$@"
        ;;
    web)
        cd /work/frontend
        status=0
        pnpm exec tsc --noEmit -p . || status=1
        pnpm exec eslint . || status=1
        pnpm exec playwright test e2e/*-logic.spec.ts || status=1
        exit $status
        ;;
    e2e)
        export DATABASE_URL="postgresql+asyncpg://tradingos:tradingos@localhost:5432/tradingos"
        # `python -m` puts the working directory on the path; a script run by its file name does
        # not, and the seed script imports `src`.
        export PYTHONPATH=/work/backend
        # The specs run the seed scripts with backend/.venv/bin/python, as CI does.
        ln -sfn /opt/venv /work/backend/.venv
        cd /work/backend
        python -m alembic upgrade head
        TRADINGOS_E2E_SEED=1 JWT_SECRET_KEY=dev-only-secret-do-not-use-in-production python scripts/seed_e2e_users.py
        mkdir -p secrets
        # The agents' memory, so its own specs run: Qdrant here, the built-in model in the image.
        mkdir -p /tmp/qdrant && (cd /tmp/qdrant && QDRANT__TELEMETRY_DISABLED=true nohup qdrant > /tmp/qdrant.log 2>&1 &)
        export QDRANT_URL=http://localhost:6333
        SECRETS_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" \
        JWT_SECRET_KEY=dev-only-secret-do-not-use-in-production CORS_ORIGINS=http://localhost:3010 \
        SECRETS_STORE_PATH=secrets/e2e_broker_credentials.enc API_RATE_LIMIT_PER_MINUTE=100000 \
        LOGIN_RATE_LIMIT_PER_MINUTE=100000 PAPER_TRADING_SYNTHETIC=true COMPANY_DATA_FETCH=off FO_UNIVERSE_FETCH=off NSE_CALENDAR_FETCH=off \
            nohup python -m uvicorn src.main:app --host 0.0.0.0 --port 8000 > /tmp/backend.log 2>&1 &
        for _ in $(seq 1 60); do curl -sf http://localhost:8000/health >/dev/null && break; sleep 1; done
        cd /work/frontend
        PORT=3010 NEXT_PUBLIC_API_URL=http://localhost:8000 nohup pnpm dev > /tmp/frontend.log 2>&1 &
        for _ in $(seq 1 120); do curl -sf http://localhost:3010 >/dev/null && break; sleep 1; done
        export PLAYWRIGHT_CHROMIUM_PATH="$(node -e "console.log(require('@playwright/test').chromium.executablePath())")"
        E2E_BASE_URL=http://localhost:3010 pnpm exec playwright test "$@"
        ;;
    shell)
        exec bash
        ;;
    *)
        echo "unknown command: $cmd (backend | lint | mutation | web | e2e | shell)" >&2
        exit 2
        ;;
esac
