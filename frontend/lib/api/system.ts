// The machine: jobs, vitals, keys, backups, readiness.
import { apiDelete, apiGet, apiPost, apiPut } from './client'

// ---- Automation schedule (Phase 19, docs/phase19-audit.md Part 1.2) --
// real live next_run_time read off the running APScheduler instances,
// never a hardcoded cadence string. Heartbeat is a plain asyncio loop
// (src.agents.scheduler.start_heartbeat_loop), not an APScheduler job, so
// it's reported separately as a fixed interval instead of a fabricated
// next_run_time. ----
export type ScheduledJob = {
  scheduler: string
  job_id: string
  trigger: string
  next_run_time: string | null
  // An administrator chose this schedule: it is kept across a restart. `default_trigger` is the
  // one the code registered the job with, which restoring puts back.
  overridden: boolean
  default_trigger: string | null
}
export type ScheduledJobsResponse = {
  jobs: ScheduledJob[]
  heartbeat_interval_seconds: number
}
export const getScheduledJobs = () => apiGet<ScheduledJobsResponse>('/api/v1/system/scheduled-jobs')

// ---- Scheduled job run-now / edit-schedule / run-history (Phase 22,
// docs/phase20-old-vs-new-comparison.md item 20) -- mutating the live
// APScheduler job in place, plus a durable history of real past firings
// (src.observability.scheduled_job_history) since APScheduler itself
// forgets a firing once it completes. ----
export type RunScheduledJobNowResponse = {
  scheduler: string
  job_id: string
  next_run_time: string | null
}
export const runScheduledJobNow = (scheduler: string, jobId: string) =>
  apiPost<RunScheduledJobNowResponse>(
    `/api/v1/system/scheduled-jobs/${encodeURIComponent(scheduler)}/${encodeURIComponent(jobId)}/run-now`
  )

export type UpdateScheduledJobRequest = {
  seconds?: number
  hour?: number
  minute?: number
}
export type UpdateScheduledJobResponse = {
  scheduler: string
  job_id: string
  trigger: string
  next_run_time: string | null
}
export const updateScheduledJobSchedule = (
  scheduler: string,
  jobId: string,
  payload: UpdateScheduledJobRequest
) =>
  apiPut<UpdateScheduledJobResponse>(
    `/api/v1/system/scheduled-jobs/${encodeURIComponent(scheduler)}/${encodeURIComponent(jobId)}/schedule`,
    payload
  )

// Puts the job back on the schedule the code registered it with and forgets the kept choice
export const restoreScheduledJobSchedule = (scheduler: string, jobId: string) =>
  apiDelete<UpdateScheduledJobResponse>(
    `/api/v1/system/scheduled-jobs/${encodeURIComponent(scheduler)}/${encodeURIComponent(jobId)}/schedule`
  )

export type ScheduledJobRunHistoryEntry = {
  scheduled_run_time: string
  finished_at: string
  status: 'succeeded' | 'failed'
  error: string | null
}
export type ScheduledJobHistoryResponse = {
  runs: ScheduledJobRunHistoryEntry[]
}
export const getScheduledJobHistory = (scheduler: string, jobId: string) =>
  apiGet<ScheduledJobHistoryResponse>(
    `/api/v1/system/scheduled-jobs/${encodeURIComponent(scheduler)}/${encodeURIComponent(jobId)}/history`
  )
// The key that signs every session. Never returned -- only where it came from
// and whether it can be trusted (a deployment started with defaults used to be
// seeded with a public placeholder).
export type JwtSigningKeyStatus = {
  created_at: string
  created_by: string
  weak: boolean
  weakness: string | null
}
export const getJwtSigningKeyStatus = () => apiGet<JwtSigningKeyStatus>('/api/v1/system/jwt-signing-key')
// SECRETS_ENCRYPTION_KEY, by fingerprint only, and whether an administrator has said it is kept off this
// machine (no backup holds it, on purpose).
export type EncryptionKeyStatus = {
  configured: boolean
  fingerprint: string | null
  confirmed_by: string | null
  confirmed_at: string | null
}
export const getEncryptionKeyStatus = () => apiGet<EncryptionKeyStatus>('/api/v1/system/encryption-key')
export const confirmEncryptionKeyCustody = () => apiPost<EncryptionKeyStatus>('/api/v1/system/encryption-key/custody')
export const rotateJwtSigningKey = () =>
  apiPost<{ rotated_at: string; rotated_by: string; sessions_revoked: number }>('/api/v1/system/jwt-signing-key/rotate')
// Backups of the database (Postgres dumps) and of the data lake. Listing reads the folders and the
// manifests only; the run that makes each backup also checks it.
export type BackupEntry = {
  backup_id: string
  // incomplete: a dump with no manifest, a manifest that cannot be read -- listed so it is seen, never to restore from
  status: 'ok' | 'incomplete'
  created_at: string
  age_seconds: number
  size_bytes: number
  /** One of the newest usable ones, which cannot be deleted. */
  protected: boolean
  sha256: string | null
  note: string | null
  // Postgres only
  alembic_revision: string | null
  audit_tip_sequence: number | null
  audit_tip_hash: string | null
  table_count: number | null
  // Lake only
  files: number | null
  // Rows held: every table's (Postgres) or every Parquet file's (lake)
  total_rows: number | null
}
export type BackupKind = {
  kind: 'postgres' | 'lake'
  directory: string
  // Newest first
  backups: BackupEntry[]
  total_bytes: number
  // Age of the newest usable backup; null when there is none
  newest_ok_age_seconds: number | null
  // No usable backup, or the newest is older than stale_after_hours
  stale: boolean
}
export type BackupsResponse = {
  stale_after_hours: number
  keep_count: number
  retention_days: number
  /** The newest this many usable backups of each kind cannot be deleted. */
  protected_count: number
  schedule: string
  postgres: BackupKind
  lake: BackupKind
  /** Null where WAL archiving is not configured. */
  wal_archive: WalArchive | null
  /** Null where no copy folder is mounted. */
  off_machine_copy: BackupCopy | null
}
/** The copies kept in the folder mounted for them (OneDrive's TradingOS-backups by default). */
export type BackupCopy = {
  /** Copying is switched on in Settings > Backups. */
  enabled: boolean
  /** The host folder is mounted into the backend. */
  mounted: boolean
  last_pass_at: string | null
  problems: string[]
}
export type BaseBackupEntry = {
  backup_id: string
  status: 'ok' | 'incomplete'
  finished_at: string | null
  size_bytes: number
  start_wal: string | null
  note: string | null
}
/** Postgres's write-ahead log archived every few minutes, and the nightly base backups it replays onto. */
export type WalArchive = {
  /** Why it is not keeping up; null when it is. */
  problem: string | null
  last_archived_wal: string | null
  last_archived_at: string | null
  segments: number
  size_bytes: number
  /** The span a restore to a moment can reach. */
  restorable_from: string | null
  restorable_to: string | null
  base_backups: BaseBackupEntry[]
}
export type PostgresBackupRun = { backup: BackupEntry; pruned: string[] }
export const getBackups = () => apiGet<BackupsResponse>('/api/v1/system/backups')
// Takes as long as the dump does (seconds to minutes); the nightly job does exactly this.
export const runPostgresBackup = () => apiPost<PostgresBackupRun>('/api/v1/system/postgres-backup')
export type BackupsDeleted = { deleted: string[]; freed_bytes: number }
export const deleteBackup = (kind: BackupKind['kind'], id: string) =>
  apiDelete<BackupsDeleted>(`/api/v1/system/backups/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`)
/** Deletes the usable backups older than the newest `keep`, and the unfinished ones. */
export const pruneBackups = (kind: BackupKind['kind'], keep: number) =>
  apiPost<BackupsDeleted>(`/api/v1/system/backups/${encodeURIComponent(kind)}/prune`, { keep })

// ---- System vitals (Phase 17 real-world testing pass) ----
export type LlmProviderHealthVitals = {
  provider: string
  last_failure_at: string | null
  last_success_at: string | null
  served_as_fallback: boolean
}
export type SystemVitals = {
  host: { cpu_percent: number; memory_percent: number; memory_used_mb: number; uptime_seconds: number }
  llm: {
    active_provider: string | null
    token_usage_today: Record<string, number>
    provider_health: LlmProviderHealthVitals[]
  }
  latency: {
    order_dispatch_p50_ms: number | null
    order_dispatch_p95_ms: number | null
    window: string
    budget_ms: number
  }
  market: { is_open: boolean; next_event_at: string }
  as_of: string
}
export const getSystemVitals = () => apiGet<SystemVitals>('/api/v1/system/vitals')

// ---- Before the first live session (gap G10): what the app checks for itself ----
export type ReadinessCheck = { key: string; label: string; ok: boolean; detail: string; where: string }
export type FirstSessionReadiness = { ready: boolean; checks: ReadinessCheck[] }
export const getFirstSessionReadiness = () => apiGet<FirstSessionReadiness>('/api/v1/system/first-session-readiness')
