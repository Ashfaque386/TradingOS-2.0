# TradingOS 2.0 in one image and one container: the web app (Next.js), the API (FastAPI), Postgres,
# Redis, Qdrant (agent memory) and an nginx reverse proxy, all run by supervisord
# (deploy/supervisord.conf) and set up by deploy/entrypoint.sh.
#
# Used two ways:
# - Locally, by docker-compose.yml (one service, `app`): the app is published on 3000 and the API on
#   8001, and the web app is built to call the API at http://localhost:8001 (NEXT_PUBLIC_API_URL),
#   so a broker sign-in callback registered against :8001 keeps working.
# - On a hosting platform (Render, Railway, Fly, a bare `docker run`): built with the default EMPTY
#   NEXT_PUBLIC_API_URL, the browser calls the API on the page's own origin and nginx, listening on
#   $PORT, sends /api and /health to the API and everything else to the web app. One port, no CORS.
#
# Data lives in volumes (see docker-compose.yml): Postgres at /var/lib/postgresql/data, its WAL
# archive at /app/wal_archive, Qdrant at /qdrant/storage, plus /app/secrets, /app/backups,
# /app/data_lake, /app/data_lake_backups and /app/audit_archive. Redis holds nothing that has to
# survive a restart. Without volumes a hosting platform loses all of it on a redeploy.

# ---- Web app (Next.js standalone output) ----
FROM node:24-alpine AS web-deps
WORKDIR /web
# extra_ca: a TLS-intercepting antivirus/proxy's root on this machine (scripts/docker-up.js passes
# .local/extra-ca.pem); absent, nothing changes.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
        && export SSL_CERT_FILE=/tmp/ca.pem; \
    fi \
    && apk add --no-cache libc6-compat && corepack enable && rm -f /tmp/ca.pem
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi \
    && pnpm install --frozen-lockfile

FROM node:24-alpine AS web-build
WORKDIR /web
RUN corepack enable
COPY --from=web-deps /web/node_modules ./node_modules
COPY frontend/ ./
# Empty (not unset) means "the page's own origin": frontend/lib/api/client.ts and lib/ws.ts fall back to
# http://localhost:8000 only when the variable is missing altogether.
ARG NEXT_PUBLIC_API_URL=""
ARG NEXT_PUBLIC_WS_URL=""
ENV NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL} \
    NEXT_PUBLIC_WS_URL=${NEXT_PUBLIC_WS_URL}
# The bundler fetches the font itself and reads its certificates from SSL_CERT_FILE, not from Node's.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
        && export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca SSL_CERT_FILE=/tmp/ca.pem; \
    fi \
    && pnpm build && rm -f /tmp/ca.pem

# ---- Qdrant: only its server binary is taken ----
FROM qdrant/qdrant:v1.20.4 AS qdrant

# ---- The agents' memory: its built-in model, at a fixed version whose checksum is verified ----
FROM python:3.12-slim AS memory-model
COPY backend/scripts/fetch_memory_model.py /fetch.py
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/extra_ca > /tmp/ca.pem \
        && export SSL_CERT_FILE=/tmp/ca.pem; \
    fi \
    && python /fetch.py /model

# ---- The image ----
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PGDATA=/var/lib/postgresql/data \
    PATH="/usr/lib/postgresql/16/bin:${PATH}"

# CI passes a value that changes on every run (ci-nightly.yml), so the apt layer below is rebuilt and
# installs Debian's current security updates instead of reusing a layer cached before they were
# published: on 2026-11-20 a cached layer kept nginx 1.26.3-3+deb13u10 after deb13u11 fixed four
# critical CVEs, and Trivy failed the image. Unset in a local build, which keeps its own layer cache.
ARG APT_REFRESH=

# extra_ca (see web-deps): the key and the Node setup script come over https with curl, and those two
# repositories over https with apt. Used for this step only; nothing of it stays in the image.
RUN --mount=type=secret,id=extra_ca,required=false \
    echo "apt refresh: ${APT_REFRESH:-local build}" \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        curl ca-certificates gnupg lsb-release supervisor gzip \
        redis-server nginx-light gettext-base libunwind8 \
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
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/nginx/sites-enabled/default /etc/apt/apt.conf.d/99extra-ca /tmp/ca.pem

# ---- API ----
WORKDIR /app
COPY backend/pyproject.toml backend/requirements.txt ./
COPY backend/src ./src
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY backend/scripts ./scripts
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat "$(python -c 'import pip._vendor.certifi as c; print(c.where())')" /run/secrets/extra_ca \
            > /tmp/ca-bundle.pem \
        && export PIP_CERT=/tmp/ca-bundle.pem; \
    fi \
    && pip install -c requirements.txt . \
    && rm -f /tmp/ca-bundle.pem \
    && sed -i 's/\r$//' scripts/api-entrypoint.sh scripts/archive-wal.sh \
    && chmod +x scripts/api-entrypoint.sh scripts/archive-wal.sh

# Agent Gateway config + NSE holiday calendar (AGENT_GATEWAY_CONFIG_PATH/NSE_HOLIDAYS_PATH default to
# config/... relative to /app). docker-compose.yml mounts the repo's config/ over it.
COPY config ./config

COPY --from=memory-model /model ./models/bge-small-en-v1.5

# ---- Web app ----
WORKDIR /app/frontend
COPY --from=web-build /web/public ./public
COPY --from=web-build /web/.next/standalone ./
COPY --from=web-build /web/.next/static ./.next/static
WORKDIR /app

# ---- Qdrant ----
COPY --from=qdrant /qdrant/qdrant /usr/local/bin/qdrant

# The API, the web app and Qdrant run as an unprivileged user; Postgres and Redis keep their own;
# only supervisord, nginx's master process and the entrypoint's one-time ownership fixes run as root.
RUN groupadd --system --gid 10001 tradingos \
    && useradd --system --uid 10001 --gid tradingos --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin tradingos \
    && mkdir -p /app/secrets /app/data_lake /app/data_lake_backups /app/audit_archive /app/backups \
        /qdrant/storage /qdrant/snapshots \
    && chown tradingos:tradingos /app/secrets /app/data_lake /app/data_lake_backups \
        /app/audit_archive /app/backups /qdrant/storage /qdrant/snapshots \
    && chown -R tradingos:tradingos /app/config \
    && mkdir -p /var/log/supervisor "$PGDATA" /app/wal_archive /var/lib/redis \
    && chown -R postgres:postgres "$PGDATA" \
    && chown postgres:tradingos /app/wal_archive && chmod 2770 /app/wal_archive \
    && chown redis:redis /var/lib/redis

COPY deploy/supervisord.conf /etc/supervisor/conf.d/tradingos.conf
COPY deploy/nginx.conf.template /etc/nginx/conf.d/tradingos.conf.template
COPY deploy/entrypoint.sh /app/entrypoint.sh
RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

# nginx listens on $PORT (hosting platforms set their own); 3000 is the web app and 8000 the API,
# which docker-compose.yml publishes directly. Postgres (5432) is published only by
# deploy/docker-compose.postgres-port.yml.
ENV PORT=8080 \
    TRUSTED_PROXIES=127.0.0.1
EXPOSE 8080 3000 8000

HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=5 \
    CMD curl -fs http://localhost:8000/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
