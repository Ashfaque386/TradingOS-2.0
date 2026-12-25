import type { BackupCopy, BackupEntry, BackupKind, BackupsDeleted, BackupsResponse, PostgresBackupRun, WalArchive } from './api'
import { addDays, todayInIndia } from './dates'
import { dayShort, many, momentShort } from './format'

// What Settings says about the backups, worked out from the API's numbers. Pure: no browser, no fetch.

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`
}

/** How long ago, in the largest sensible unit: minutes under an hour, hours under two days, then days. */
export function formatAge(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '—'
  if (seconds < 60) return 'under a minute ago'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 48) return `${hours} h ago`
  return `${Math.floor(hours / 24)} days ago`
}

export type BackupSummary = { tone: 'ok' | 'warn'; text: string }

/**
 * One line per kind: is there a backup a person could restore from, and is it recent enough. A newer
 * attempt that did not finish is said too: the page would otherwise show a fresh-looking row that cannot
 * be used.
 */
export function backupSummary(kind: BackupKind, staleAfterHours: number): BackupSummary {
  if (!kind.backups.some((b) => b.status === 'ok') || kind.newest_ok_age_seconds === null) {
    return {
      tone: 'warn',
      text: kind.kind === 'postgres' ? 'There is no backup of the database, so nothing to restore it from.' : 'There is no backup of the market data. The app would have to fetch it all again.',
    }
  }
  const unfinished = kind.backups[0]?.status === 'incomplete' ? ' The latest attempt did not finish and cannot be used.' : ''
  const age = formatAge(kind.newest_ok_age_seconds)
  if (kind.stale) return { tone: 'warn', text: `The newest is from ${age}, more than the ${staleAfterHours} hours you allow. Check the nightly job in System > Health.${unfinished}` }
  return { tone: unfinished ? 'warn' : 'ok', text: `The newest is from ${age}.${unfinished}` }
}

/** The page's first line: when the database was last backed up, and whether anything needs a look. */
export function backupHeadline(data: Pick<BackupsResponse, 'postgres' | 'lake' | 'stale_after_hours'>, now: Date): { tone: 'ok' | 'warn' | 'bad'; title: string } {
  const newest = data.postgres.backups.find((b) => b.status === 'ok')
  if (!newest) return { tone: 'bad', title: 'The database has no backup' }
  const [day, clock] = momentShort(newest.created_at).split(', ')
  const today = todayInIndia(now)
  const when = day === dayShort(today) ? `today at ${clock}` : day === dayShort(addDays(today, -1)) ? `yesterday at ${clock}` : `on ${day}`
  return { tone: data.postgres.stale || data.lake.stale ? 'warn' : 'ok', title: `Backed up ${when}` }
}

/** What "Back up now" reports once it has finished. */
export function backupRunSummary(run: PostgresBackupRun): string {
  const removed = run.pruned.length
  const tail = removed === 0 ? '' : ` ${many(removed, 'old one')} went, as set under What is kept.`
  return `Backed up and checked: ${formatBytes(run.backup.size_bytes)}.${tail}`
}

/** The one-line description of a row's contents, for the table. */
export function backupContents(kind: BackupKind['kind'], entry: BackupEntry): string {
  if (entry.status !== 'ok') return entry.note ?? 'not usable'
  const rows = entry.total_rows === null ? '' : `${entry.total_rows.toLocaleString('en-IN')} rows`
  if (kind === 'lake') return [entry.files === null ? '' : `${entry.files.toLocaleString('en-IN')} files`, rows].filter(Boolean).join(', ')
  const tip = entry.audit_tip_sequence === null ? 'audit log empty' : `audit entry ${entry.audit_tip_sequence}`
  return [entry.table_count === null ? '' : `${entry.table_count} tables`, rows, tip].filter(Boolean).join(', ')
}

/** The point-in-time line: can the database be restored to a moment, and between when. */
export function walArchiveSummary(archive: WalArchive): BackupSummary {
  if (archive.problem) return { tone: 'warn', text: archive.problem }
  if (!archive.restorable_from || !archive.restorable_to) {
    return { tone: 'warn', text: 'Changes are being kept, but there is nothing to replay them onto until tonight’s backup, or Back up now.' }
  }
  return { tone: 'ok', text: `To any moment from ${momentShort(archive.restorable_from)} to ${momentShort(archive.restorable_to)}.` }
}

/** Whether the backups also exist somewhere other than this computer. */
export function copySummary(copy: BackupCopy | null): BackupSummary {
  if (!copy || !copy.mounted) return { tone: 'warn', text: 'No copy folder is set up, so the backups exist only on this computer.' }
  if (!copy.enabled) return { tone: 'warn', text: 'Copying to OneDrive is switched off below, so the backups exist only on this computer.' }
  if (copy.problems.length > 0) return { tone: 'warn', text: `The last copy had problems: ${copy.problems.join('; ')}` }
  if (!copy.last_pass_at) return { tone: 'warn', text: 'No copy has been made yet. The first follows within five minutes.' }
  return { tone: 'ok', text: `Copied to OneDrive, last on ${momentShort(copy.last_pass_at)}.` }
}

/** What "keep the newest N" would delete: the usable ones past the Nth, and the unfinished ones a day
 * old (a younger one may be the one being written). */
export function pruneCount(kind: BackupKind, keep: number): { count: number; bytes: number } {
  let usable = 0
  const goes = kind.backups.filter((b) => (b.status === 'ok' ? ++usable > keep : b.age_seconds >= 86_400))
  return { count: goes.length, bytes: goes.reduce((sum, b) => sum + b.size_bytes, 0) }
}

/** What deleting did. */
export function deletedWords(result: BackupsDeleted): string {
  return result.deleted.length === 0 ? 'There was nothing to delete.' : `Deleted ${many(result.deleted.length, 'backup')}, ${formatBytes(result.freed_bytes)} freed.`
}
