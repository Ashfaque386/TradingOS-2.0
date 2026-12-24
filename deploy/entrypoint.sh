#!/bin/sh
# The image's ENTRYPOINT (Dockerfile). Runs as root, once, before supervisord
# (deploy/supervisord.conf) starts Postgres, Redis, Qdrant, the API, the web app and nginx.
set -e

PGBIN=/usr/lib/postgresql/16/bin
PGDATA="${PGDATA:-/var/lib/postgresql/data}"
POSTGRES_USER="${POSTGRES_USER:-tradingos}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-tradingos}"
POSTGRES_DB="${POSTGRES_DB:-tradingos}"
WAL_ARCHIVE_DIR=/app/wal_archive

# Optional: trust one extra root certificate for the API's outbound HTTPS (broker, LLM, Telegram...),
# e.g. a TLS-intercepting antivirus/proxy on the host (Norton Web/Mail Shield) that re-signs those
# sites with its own root -- without it every call fails "CERTIFICATE_VERIFY_FAILED" and Settings
# shows "could not reach <broker>". EXTRA_CA_PEM is the PEM text (scripts/docker-up.js fills it from
# .local/extra-ca.pem); it is also read from /extra-ca/extra-ca.pem, the repo's .local/ directory
# mounted by docker-compose.yml, so a stack started any way at all trusts it.
EXTRA_CA_FILE_IN_IMAGE=/extra-ca/extra-ca.pem
if [ -z "${EXTRA_CA_PEM:-}" ] && [ -s "$EXTRA_CA_FILE_IN_IMAGE" ] \
        && grep -q 'BEGIN CERTIFICATE' "$EXTRA_CA_FILE_IN_IMAGE"; then
    EXTRA_CA_PEM="$(cat "$EXTRA_CA_FILE_IN_IMAGE")"
fi
if [ -n "${EXTRA_CA_PEM:-}" ]; then
    CA_BUNDLE=/etc/ssl/tradingos-ca-bundle.pem
    {
        cat "$(python -c 'import certifi; print(certifi.where())')"
        printf '\n%s\n' "$EXTRA_CA_PEM"
    } > "$CA_BUNDLE"
    export SSL_CERT_FILE="$CA_BUNDLE" REQUESTS_CA_BUNDLE="$CA_BUNDLE" CURL_CA_BUNDLE="$CA_BUNDLE"
    echo "[entrypoint] Outbound HTTPS also trusts the extra certificate."
fi

# The API, the web app and Qdrant run as the unprivileged `tradingos` user, but a volume may have been
# filled by an earlier version that ran as root (or be fresh and root-owned): hand each over once. The
# top directory's owner says whether that has been done, so a restart does not walk a large data lake.
for dir in /app/secrets /app/data_lake /app/data_lake_backups /app/audit_archive /app/backups \
        /app/config /qdrant/storage /qdrant/snapshots; do
    mkdir -p "$dir"
    if [ "$(stat -c %U "$dir")" != "tradingos" ]; then
        echo "[entrypoint] Giving $dir to the tradingos user"
        chown -R tradingos:tradingos "$dir" \
            || echo "[entrypoint] WARNING: could not change the owner of $dir; writes there may fail"
    fi
done

mkdir -p "$PGDATA"
chown -R postgres:postgres "$PGDATA"

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    echo "[entrypoint] Initializing Postgres data directory at $PGDATA"
    su postgres -c "$PGBIN/initdb -D $PGDATA --username=postgres --auth=trust"

    # Reachable from outside the container only when deploy/docker-compose.postgres-port.yml publishes it,
    # and then only with the app role's password.
    echo "listen_addresses = '*'" >> "$PGDATA/postgresql.conf"
    echo "host all all 0.0.0.0/0 scram-sha-256" >> "$PGDATA/pg_hba.conf"

    su postgres -c "$PGBIN/pg_ctl -D $PGDATA -o '-c listen_addresses=localhost' -w start"

    cat > /tmp/tradingos-init.sql <<SQL
CREATE ROLE ${POSTGRES_USER} WITH LOGIN PASSWORD '${POSTGRES_PASSWORD}' CREATEDB;
CREATE DATABASE ${POSTGRES_DB} OWNER ${POSTGRES_USER};
SQL
    chmod 644 /tmp/tradingos-init.sql
    su postgres -c "psql -v ON_ERROR_STOP=1 --username postgres -f /tmp/tradingos-init.sql"
    rm -f /tmp/tradingos-init.sql

    su postgres -c "$PGBIN/pg_ctl -D $PGDATA -m fast -w stop"
    echo "[entrypoint] Postgres initialized."
else
    echo "[entrypoint] Postgres data directory already initialized."
fi

# WAL archiving (backend/src/data/wal_archive.py): every finished WAL segment is gzipped into the
# archive volume (backend/scripts/archive-wal.sh), at least every five minutes when anything was
# written, so the database can be restored to any moment between a nightly base backup and now.
# Written on every start, so an existing cluster gets it too. The archive belongs to postgres, with
# the API's group so the backend can read, copy and prune it.
mkdir -p "$WAL_ARCHIVE_DIR"
chown postgres:tradingos "$WAL_ARCHIVE_DIR"
chmod 2770 "$WAL_ARCHIVE_DIR"
mkdir -p "$PGDATA/conf.d"
if ! grep -q "^include_dir = 'conf.d'" "$PGDATA/postgresql.conf"; then
    echo "include_dir = 'conf.d'" >> "$PGDATA/postgresql.conf"
fi
cat > "$PGDATA/conf.d/tradingos-archive.conf" <<CONF
# Written by deploy/entrypoint.sh on every start; edits here are overwritten.
wal_level = replica
archive_mode = on
archive_timeout = 300
archive_command = 'WAL_ARCHIVE_DIR=$WAL_ARCHIVE_DIR /app/scripts/archive-wal.sh %p %f'
CONF
chown -R postgres:postgres "$PGDATA/conf.d"

# Segments archived before archive-wal.sh gzipped them (until December 2026) are gzipped once, in
# the background and at low priority, so the container starts at once. Each is written under a
# temporary name and the plain file removed only after the .gz is in place; restores read both.
(
    cd "$WAL_ARCHIVE_DIR" || exit 0
    for f in $(ls | grep -E '^[0-9A-F]{24}$'); do
        [ -f "$f.gz" ] && { rm -f "$f"; continue; }
        su postgres -s /bin/sh -c "nice -n 19 gzip -1 -c '$f' > '$f.gz.partial' \
            && chmod 0640 '$f.gz.partial' && mv '$f.gz.partial' '$f.gz' && rm -f '$f'" \
            || { rm -f "$f.gz.partial"; break; }
    done
) &

mkdir -p /var/lib/redis
chown -R redis:redis /var/lib/redis

export PORT="${PORT:-8080}"
envsubst '${PORT}' < /etc/nginx/conf.d/tradingos.conf.template > /etc/nginx/conf.d/tradingos.conf

exec supervisord -n -c /etc/supervisor/conf.d/tradingos.conf
