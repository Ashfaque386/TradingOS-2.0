# What the container runs

The root [`Dockerfile`](../Dockerfile) builds one image that holds the whole app: the web app, the API,
Postgres, Redis, Qdrant and nginx.

| File | What it is |
|---|---|
| `entrypoint.sh` | Runs first: hands the data folders to the right users, prepares Postgres, starts supervisord |
| `supervisord.conf` | The six programs and the user each one runs as |
| `nginx.conf.template` | One address for both the web app and the API, on `$PORT` |
| `docker-compose.postgres-port.yml` | Add-on, off unless named: Postgres for a tool on this machine |
| `docker-compose.proxy.yml`, `caddy/` | Add-on, off unless named: HTTPS for other devices ([runbook](../docs/runbooks/tls-proxy.md)) |
| `test/` | The image that runs every check CI runs, on this machine |

An add-on is named from the repository root, where its paths are read from:

```bash
docker compose -f docker-compose.yml -f deploy/docker-compose.postgres-port.yml up -d
```

## On this machine

`node scripts/docker-up.js -d` from the repository root: see the [README](../README.md).

## On a hosting platform (Render, Railway, Fly, a plain `docker run`)

One service, built from the root `Dockerfile` with nothing set, is enough to try it: nginx listens on the
`PORT` the platform gives and sends `/api` and `/health` to the API and everything else to the web app, so
the browser only ever talks to one address.

Worth setting for anything more than a try-out:

- `SECRETS_ENCRYPTION_KEY`: without it, broker, AI-model and alert credentials cannot be saved. Make one with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
- `DEFAULT_ADMIN_EMAIL` and `DEFAULT_ADMIN_PASSWORD`: the administrator is then there at every start.
  Without them the first person to register becomes the administrator, so register before sharing the address.

**Keep the data.** Everything lives in the container unless volumes are attached, and most platforms wipe a
container's own disk on a restart or redeploy. Attach one at each of these: `/var/lib/postgresql/data` (the
database: users, trades, the audit log), `/app/wal_archive`, `/qdrant/storage`, `/app/secrets`,
`/app/data_lake`, `/app/data_lake_backups`, `/app/audit_archive`, `/app/backups`. Redis holds nothing that
has to survive.

The image the nightly CI run publishes, run that way:

```bash
docker run -d -p 8080:8080 \
  -v tradingos_pgdata:/var/lib/postgresql/data -v tradingos_wal:/app/wal_archive \
  -v tradingos_qdrant:/qdrant/storage -v tradingos_secrets:/app/secrets \
  -v tradingos_data_lake:/app/data_lake -v tradingos_data_lake_backups:/app/data_lake_backups \
  -v tradingos_audit_archive:/app/audit_archive -v tradingos_backups:/app/backups \
  -e SECRETS_ENCRYPTION_KEY=<the key> \
  ghcr.io/ashfaque386/tradingos-2.0-app:latest
```

## Who runs as whom

supervisord and nginx's master process run as root, which they need to give each program its user and to bind
the port. Postgres and Redis run as their own users; the API, the web app and Qdrant run as `tradingos` (uid
10001). The entrypoint hands the data folders to that user on the first start after an upgrade.

nginx is the only neighbour the API sees, so the image sets `TRUSTED_PROXIES=127.0.0.1`. Behind a platform that
ends HTTPS itself, nginx passes the platform's `X-Forwarded-Proto` on, and the session cookie is marked Secure
from it.
