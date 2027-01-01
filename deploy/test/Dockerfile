# The one local test container (on demand): everything CI runs, on this machine, in one place.
# Postgres, Redis, the backend's Python environment with its dev tools, the web app's node_modules and
# Playwright's Chromium are baked in; the checkout is mounted read-only at /src and copied to /work
# before every command (deploy/test/run.sh), so uncommitted changes are tested and a mutation run can
# never touch the real files.
#
#   docker build -f deploy/test/Dockerfile -t tradingos-2.0-test .
#   docker run --rm --name TradingOS-2.0-Test -v "$PWD:/src:ro" tradingos-2.0-test backend -n 4
#
# `--rm`: the container (and its throwaway database) is gone when the command finishes.
# On a machine whose antivirus re-signs https (its root certificate in .local/extra-ca.pem), build with
#   EXTRA_CA_PEM="$(cat .local/extra-ca.pem)" docker build --secret id=extra_ca,env=EXTRA_CA_PEM ...
# Commands: backend [pytest args] | lint | mutation <module> | web | e2e [playwright args] | shell.

# ---- The agents' memory: its built-in model, at a fixed version whose checksum is verified ----
FROM python:3.12-slim AS memory-model
COPY backend/scripts/fetch_memory_model.py /fetch.py
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
        && export SSL_CERT_FILE=/tmp/ca.pem; \
    fi \
    && python /fetch.py /model

FROM qdrant/qdrant:v1.21.0 AS qdrant

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PATH="/opt/venv/bin:/usr/lib/postgresql/16/bin:${PATH}" \
    PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers \
    PGDATA=/var/lib/postgresql/data

# extra_ca: that root, if there is one, for this step's downloads only.
RUN --mount=type=secret,id=extra_ca,required=false \
    apt-get update \
    && apt-get install -y --no-install-recommends \
        curl ca-certificates gnupg lsb-release redis-server rsync procps libunwind8 \
    && if [ -s /run/secrets/extra_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
        && echo 'Acquire::https::CAInfo "/tmp/ca.pem";' > /etc/apt/apt.conf.d/99extra-ca \
        && export CURL_CA_BUNDLE=/tmp/ca.pem NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; \
    fi \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc --fail \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16 \
    && curl -fsSL https://deb.nodesource.com/setup_24.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g corepack@latest && corepack enable \
    && rm -rf /var/lib/apt/lists/* /etc/apt/apt.conf.d/99extra-ca /tmp/ca.pem

# ---- Backend: the same pins as CI (pip install -c requirements.txt ".[dev]") ----
COPY backend/pyproject.toml backend/requirements.txt /opt/backend/
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat "$(python -c 'import pip._vendor.certifi as c; print(c.where())')" /run/secrets/extra_ca \
            > /tmp/ca-bundle.pem && export PIP_CERT=/tmp/ca-bundle.pem; \
    fi \
    && python -m venv /opt/venv \
    && python -c "import tomllib; p = tomllib.load(open('/opt/backend/pyproject.toml', 'rb'))['project']; print('\n'.join(p['dependencies'] + p['optional-dependencies']['dev']))" \
        > /tmp/deps.txt \
    && /opt/venv/bin/pip install -q -c /opt/backend/requirements.txt -r /tmp/deps.txt \
    && rm -f /tmp/ca-bundle.pem

# ---- The agents' memory, as in the app's image: its built-in model and Qdrant (for e2e) ----
COPY --from=memory-model /model /app/models/bge-small-en-v1.5
COPY --from=qdrant /qdrant/qdrant /usr/local/bin/qdrant

# ---- Web app: node_modules where the copied checkout will be, and Chromium ----
WORKDIR /work/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi \
    && pnpm install --frozen-lockfile \
    && pnpm exec playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /work

COPY deploy/test/run.sh /usr/local/bin/tradingos-test
RUN sed -i 's/\r$//' /usr/local/bin/tradingos-test && chmod +x /usr/local/bin/tradingos-test

ENTRYPOINT ["/usr/local/bin/tradingos-test"]
CMD ["backend"]
