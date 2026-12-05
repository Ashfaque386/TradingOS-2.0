# Restoring the database to a moment (WAL archive)

The nightly dump (`postgres-restore.md`) can only bring the database back to 22:45 last night. Since 2026-12-04
Postgres also hands every finished piece of its write-ahead log (WAL) to an archive, and a base backup is made each
night beside the dump. Replaying the archive onto a base backup brings the database back to any moment between that
base backup and the newest archived segment: a few minutes ago, not last night.

## What runs, and where it is

| | |
|---|---|
| Archiving | Postgres runs `scripts/archive-wal.sh` for each finished 16 MB WAL segment. With `archive_timeout = 300` a segment is closed at least every five minutes when anything was written, so at most about five minutes of changes are only in the database. The settings are written by `backend/scripts/container-entrypoint.sh` on every start (`$PGDATA/conf.d/tradingos-archive.conf`). |
| Archive | the `tradingos-2.0_wal_archive` volume, at `/app/wal_archive` in the backend container. Owned by `postgres`, readable by the API's group. |
| Base backups | `pg_basebackup` (compressed tar, no WAL of its own) right after each nightly dump, into `/app/backups/base/base-<UTC time>/`, with `tradingos-manifest.json` (WAL start and end, checksums, schema revision, audit tip). Same retention as the dumps (Settings > Operating values > Backups); the newest is never removed. |
| Pruning | WAL older than the oldest kept base backup is removed after each base backup: nothing could replay it. |
| Watching | every five minutes the backend reads `pg_stat_archiver`. Archiving off, a failing archive command, or changes waiting more than 15 minutes since the last archived segment opens a critical engine alert ("WAL archiving is not keeping up") and sets `tradingos_wal_archive_problem`. A failed base backup is its own alert ("The nightly base backup failed"); the dump still counts. |
| Settings | Settings > System and backups > "Restore to a moment" says the span a restore can reach and lists the base backups. |

An idle database archives nothing, and that is not an alert: only changes written since the last archived segment
ended count as waiting.

## Restoring

Everything below runs inside the backend container and never touches the live database.

```bash
docker exec TradingOS-2.0-Backend python -m scripts.restore_pitr list
```

prints the base backups and the span ("Restorable to any moment from ... to ... IST").

```bash
docker exec TradingOS-2.0-Backend python -m scripts.restore_pitr restore --to "2026-12-05 14:32" --into /tmp/pitr
```

`--to` is India time (or an ISO time with its own offset). It:

1. picks the newest base backup that had finished by then and checks its files against its manifest;
2. refuses when the archive's newest segment is older than the moment asked for;
3. unpacks it into `--into` (which must not exist), adds `recovery.signal` and a `postgresql.auto.conf` with the
   archive as `restore_command`, the moment as `recovery_target_time`, archiving off, its own port (5544) and a
   socket in that directory only (no TCP);
4. starts a second Postgres on it as the `postgres` user and waits for recovery to reach the moment;
5. checks the result: the audit chain verifies and is append-only, nothing in it is later than the moment, and its
   newest entry is the live database's entry with the same sequence (the restore is the start of the live history);
6. stops it, unless `--keep-running` (then `psql -h /tmp/pitr -p 5544 -U postgres tradingos` looks at it).

`--no-live` skips the comparison with the live database (when the live one is the thing that was lost).

## Putting a restored directory in place of the live one

Only when the live database is lost or wrong. The restored directory is a whole cluster, so restore it onto a volume
that outlives the container, then swap it in with the backend stopped:

1. Back up what is there now (Settings > Back up now, if it still runs).
2. Restore onto the backups volume:
   `docker exec TradingOS-2.0-Backend python -m scripts.restore_pitr restore --to "..." --into /app/backups/pitr-restore`
3. Stop the console and the backend: `docker compose stop frontend backend`.
4. With a one-off container on the two volumes, keep the old cluster aside, put the restored one in its place, and drop
   the lines `restore_pitr.py` added (its port, socket and archive settings):

   ```bash
   docker run --rm -v tradingos-2.0_pgdata:/pgdata -v tradingos-2.0_backups:/backups \
     --entrypoint sh tradingos-2.0-backend:latest -c '
       mkdir /backups/pgdata-before && mv /pgdata/* /backups/pgdata-before/ &&
       mv /backups/pitr-restore/* /pgdata/ && rmdir /backups/pitr-restore &&
       sed -i "/# restore_pitr.py/,\$d" /pgdata/postgresql.auto.conf &&
       chown -R postgres:postgres /pgdata && chmod 700 /pgdata'
   ```

5. `docker compose start backend frontend`: the entrypoint writes the archive settings again, supervisord starts
   Postgres and the API, and the API applies any newer migrations.
6. A restore starts a new timeline: take a backup at once (Back up now) so the next restore has a base backup on it.
   Remove `pgdata-before` from the backups volume once the restored database has been checked.

## Drill record

| Date | Where | What was restored | Result |
|---|---|---|---|
| 2026-12-04 | a throwaway container built from the backend image | a fresh cluster archived with these settings, a base backup, a write A, the moment, a write B, a restore to the moment | the restored database held A and not B; every check passed |
| 2026-12-05 | the live stack (`f822c14`), into `/tmp/pitr-drill` in the backend container | the live data to 15:50 IST: base backup `20261204T171500Z` (22:45 IST the night before, 12.8 MB) and the archive (210 segments, 3.5 GB) | 20 s, every check passed: schema `d8b4f2a6c9e1`; 918 audit entries verify; the newest, #918 (Zerodha connected, 10:24 IST), is the live database's #918. The restored cluster was 299 MB; the second Postgres stopped by itself and the directory was removed. The live database was only read |

The command for the second:

```bash
docker exec TradingOS-2.0-Backend python -m scripts.restore_pitr restore --to "2026-12-05 15:50" --into /tmp/pitr-drill
```

## What is not covered

- `SECRETS_ENCRYPTION_KEY` and the encrypted stores are not in the database (see `postgres-restore.md`).
- The archive and the base backups sit on this machine; Settings copies them off it (see the backup copy folder in
  Settings > Operating values > Backups).
