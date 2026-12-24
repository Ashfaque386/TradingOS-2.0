#!/usr/bin/env bash
# The push lane of CI (.github/workflows/ci.yml), run locally before a push: the backend's lint,
# format, types and security checks, its suite in parallel, and the console's type check, lint and
# logic specs. The browser smoke set needs the whole stack up (scripts/e2e-stack.sh, then
# `E2E_SMOKE=1 pnpm test:e2e` from frontend/).
#
#   scripts/check-fast.sh            # everything below
#   scripts/check-fast.sh backend    # only the backend half
#   scripts/check-fast.sh frontend   # only the console half
#
# The backend half needs DATABASE_URL and REDIS_URL pointing at a test server (the database name
# must contain "test"; each parallel worker makes its own copy) and the backend's dev extras
# installed. Set PYTEST_WORKERS to change the worker count (default: auto).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
part="${1:-all}"
started=$(date +%s)

if [[ "$part" == "all" || "$part" == "backend" ]]; then
  (
    cd "$root/backend"
    echo "== backend: ruff, format, bandit, mypy"
    ruff check src tests scripts
    ruff format --check src tests scripts
    bandit -c pyproject.toml -r src -q
    mypy src
    echo "== backend: pytest (${PYTEST_WORKERS:-auto} workers)"
    pytest -q -n "${PYTEST_WORKERS:-auto}" --dist loadfile
  )
fi

if [[ "$part" == "all" || "$part" == "frontend" ]]; then
  (
    cd "$root/frontend"
    echo "== console: typecheck, lint, logic specs"
    pnpm run typecheck
    pnpm run lint
    pnpm run test:logic
  )
fi

echo "== fast lane passed in $(( $(date +%s) - started ))s"
