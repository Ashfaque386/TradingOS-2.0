# Single-container image: Postgres 16 and the FastAPI app run as two
# supervisord-managed processes inside one container, rather than as
# separate containers. See docker-compose.yml at the repo root (one
# service) and backend/supervisord.conf for the process definitions.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PGDATA=/var/lib/postgresql/data \
    PATH="/usr/lib/postgresql/16/bin:${PATH}"

# CI passes a value that changes on every run (ci.yml), so the apt layer below is rebuilt and installs
# Debian's current security updates instead of reusing a layer cached before they were published: on
# 2026-11-20 a cached layer kept nginx 1.26.3-3+deb13u10 after deb13u11 fixed four critical CVEs, and
# Trivy failed the image. Unset in a local build, which keeps its own layer cache.
ARG APT_REFRESH=

# Postgres 16 via the PGDG apt repo (Debian bookworm ships PG15 by default).
RUN echo "apt refresh: ${APT_REFRESH:-local build}" \
    && apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg lsb-release supervisor \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc --fail \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-16 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY src ./src
COPY alembic ./alembic
COPY alembic.ini ./
COPY scripts ./scripts

# EXTRA_CA_PEM (docker-compose.yml's `extra_ca` secret) is optional: with it, pip also trusts a
# TLS-intercepting proxy's root; without it this is the plain `pip install .`. Not kept in the image.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then \
        cat "$(python -c 'import pip._vendor.certifi as c; print(c.where())')" /run/secrets/extra_ca \
            > /tmp/ca-bundle.pem \
        && export PIP_CERT=/tmp/ca-bundle.pem; \
    fi \
    && pip install -c requirements.txt . \
    && rm -f /tmp/ca-bundle.pem \
    && sed -i 's/\r$//' scripts/container-entrypoint.sh scripts/api-entrypoint.sh scripts/archive-wal.sh \
    && chmod +x scripts/container-entrypoint.sh scripts/api-entrypoint.sh scripts/archive-wal.sh

# The API runs as an unprivileged user. Only supervisord (which must start as root to give each program
# its user) and the entrypoint's one-time ownership fix run as root; Postgres keeps its own `postgres` user.
# The directories the API writes are created here owned by that user, so a fresh named volume mounted on
# one inherits it; container-entrypoint.sh hands over a volume an earlier, root-running version filled.
RUN groupadd --system --gid 10001 tradingos \
    && useradd --system --uid 10001 --gid tradingos --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin tradingos \
    && mkdir -p /app/secrets /app/data_lake /app/data_lake_backups /app/audit_archive /app/backups \
        /app/alertmanager_token \
    && chown tradingos:tradingos /app/secrets /app/data_lake /app/data_lake_backups \
        /app/audit_archive /app/backups /app/alertmanager_token

COPY supervisord.conf /etc/supervisor/conf.d/tradingos.conf

# The WAL archive (scripts/archive-wal.sh) belongs to postgres, with the API's group: a fresh named volume
# mounted on it inherits that.
RUN mkdir -p /var/log/supervisor "$PGDATA" /app/wal_archive \
    && chown -R postgres:postgres "$PGDATA" \
    && chown postgres:tradingos /app/wal_archive && chmod 2770 /app/wal_archive

EXPOSE 8000 5432

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=5 \
    CMD curl -f http://localhost:8000/health || exit 1

ENTRYPOINT ["/app/scripts/container-entrypoint.sh"]
