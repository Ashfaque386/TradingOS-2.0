import { expect, test } from '@playwright/test'
import type { BackupCopy, BackupEntry, BackupKind, PostgresBackupRun, WalArchive } from '../lib/api'
import {
  backupContents,
  backupHeadline,
  backupRunSummary,
  backupSummary,
  formatAge,
  formatBytes,
  copySummary,
  deletedWords,
  pruneCount,
  walArchiveSummary,
} from '../lib/backups'

// What Settings says about the backups. No browser, no backend: each case states the answer worked out by hand.

const entry = (over: Partial<BackupEntry> = {}): BackupEntry => ({
  backup_id: '20261101T171500Z',
  status: 'ok',
  created_at: '2026-11-01T17:15:00Z',
  age_seconds: 3600,
  size_bytes: 125_687,
  protected: false,
  sha256: 'ab'.repeat(32),
  note: null,
  alembic_revision: null,
  audit_tip_sequence: null,
  audit_tip_hash: null,
  table_count: null,
  files: null,
  total_rows: null,
  ...over,
})

const kind = (over: Partial<BackupKind> = {}): BackupKind => ({
  kind: 'postgres',
  directory: '/app/backups',
  backups: [entry()],
  total_bytes: 125_687,
  newest_ok_age_seconds: 3600,
  stale: false,
  ...over,
})

test.describe('sizes', () => {
  test('are shown in the unit a person reads', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1023)).toBe('1023 B')
    expect(formatBytes(1024)).toBe('1.0 KB')
    expect(formatBytes(125_687)).toBe('123 KB')
    expect(formatBytes(5 * 1024 * 1024 + 300_000)).toBe('5.3 MB')
    expect(formatBytes(2.5 * 1024 ** 3)).toBe('2.5 GB')
  })

  test('a size that makes no sense is a dash, never "NaN KB"', () => {
    expect(formatBytes(-1)).toBe('—')
    expect(formatBytes(Number.NaN)).toBe('—')
  })
})

test.describe('how long ago', () => {
  test('is minutes, then hours, then days', () => {
    expect(formatAge(5)).toBe('under a minute ago')
    expect(formatAge(60)).toBe('1 min ago')
    expect(formatAge(59 * 60 + 59)).toBe('59 min ago')
    expect(formatAge(3600)).toBe('1 h ago')
    expect(formatAge(47 * 3600 + 3599)).toBe('47 h ago')
    expect(formatAge(48 * 3600)).toBe('2 days ago')
    expect(formatAge(100 * 3600)).toBe('4 days ago')
  })

  test('an age that makes no sense is a dash', () => {
    expect(formatAge(-5)).toBe('—')
    expect(formatAge(Number.POSITIVE_INFINITY)).toBe('—')
  })
})

test.describe('the one line about each kind of backup', () => {
  test('a recent backup is fine, and says how old it is', () => {
    expect(backupSummary(kind(), 36)).toEqual({ tone: 'ok', text: 'The newest is from 1 h ago.' })
  })

  test('no backup at all is a warning that names what is at risk', () => {
    const none = kind({ backups: [], newest_ok_age_seconds: null, stale: true })
    expect(backupSummary(none, 36)).toEqual({ tone: 'warn', text: 'There is no backup of the database, so nothing to restore it from.' })
    expect(backupSummary({ ...none, kind: 'lake' }, 36).text).toBe('There is no backup of the market data. The app would have to fetch it all again.')
  })

  test('an old backup says how old, against the limit, and where to look', () => {
    const old = kind({ backups: [entry({ age_seconds: 40 * 3600 })], newest_ok_age_seconds: 40 * 3600, stale: true })
    expect(backupSummary(old, 36)).toEqual({
      tone: 'warn',
      text: 'The newest is from 40 h ago, more than the 36 hours you allow. Check the nightly job in System > Health.',
    })
  })

  test('a newer attempt that did not finish is said, so a fresh-looking row is not mistaken for a backup', () => {
    const unfinished = entry({ backup_id: '20261101T170000Z', status: 'incomplete', note: 'the dump has no manifest: it did not finish', age_seconds: 600 })
    expect(backupSummary(kind({ backups: [unfinished, entry({ age_seconds: 5 * 3600 })], newest_ok_age_seconds: 5 * 3600 }), 36)).toEqual({
      tone: 'warn',
      text: 'The newest is from 5 h ago. The latest attempt did not finish and cannot be used.',
    })
  })

  test('only unfinished attempts is the same as none', () => {
    const only = kind({ backups: [entry({ status: 'incomplete' })], newest_ok_age_seconds: null, stale: true })
    expect(backupSummary(only, 36).text).toBe('There is no backup of the database, so nothing to restore it from.')
  })
})

test.describe('the first line of the page', () => {
  const data = (over: Partial<BackupKind> = {}, lake: Partial<BackupKind> = {}) => ({ postgres: kind(over), lake: kind({ kind: 'lake', ...lake }), stale_after_hours: 36 })

  test('says when, in India time: today, yesterday, or the day', () => {
    // 1 Nov 2026, 17:15 UTC is 10:45 PM in India
    expect(backupHeadline(data(), new Date('2026-11-01T18:00:00Z'))).toEqual({ tone: 'ok', title: 'Backed up today at 10:45 PM' })
    expect(backupHeadline(data(), new Date('2026-11-01T18:45:00Z')).title).toBe('Backed up yesterday at 10:45 PM')
    expect(backupHeadline(data({ stale: true }), new Date('2026-11-05T06:00:00Z'))).toEqual({ tone: 'warn', title: 'Backed up on 1 Nov 2026' })
  })

  test('an unfinished attempt is not a backup, and market data that is behind counts too', () => {
    expect(backupHeadline(data({ backups: [entry({ status: 'incomplete' })] }), new Date('2026-11-01T18:00:00Z'))).toEqual({ tone: 'bad', title: 'The database has no backup' })
    expect(backupHeadline(data({}, { stale: true }), new Date('2026-11-01T18:00:00Z')).tone).toBe('warn')
  })
})

test.describe('what "Back up now" reports', () => {
  const run = (pruned: string[]): PostgresBackupRun => ({ backup: entry({ size_bytes: 5 * 1024 * 1024 + 300_000 }), pruned })

  test('the size, that it was checked, and how many old ones went', () => {
    expect(backupRunSummary(run([]))).toBe('Backed up and checked: 5.3 MB.')
    expect(backupRunSummary(run(['a']))).toBe('Backed up and checked: 5.3 MB. 1 old one went, as set under What is kept.')
    expect(backupRunSummary(run(['a', 'b']))).toContain('2 old ones went')
  })
})

test.describe('deleting', () => {
  test('keeping the newest few takes the usable ones past them, and unfinished ones a day old', () => {
    const day = 86_400
    const all = kind({
      backups: [
        entry({ status: 'incomplete', age_seconds: 600, size_bytes: 1 }), // may be the one being written
        entry({ age_seconds: day, size_bytes: 10 }),
        entry({ age_seconds: 2 * day, size_bytes: 20 }),
        entry({ status: 'incomplete', age_seconds: 3 * day, size_bytes: 5 }),
        entry({ age_seconds: 4 * day, size_bytes: 30 }),
        entry({ age_seconds: 5 * day, size_bytes: 40 }),
      ],
    })
    expect(pruneCount(all, 3)).toEqual({ count: 2, bytes: 45 })
    expect(pruneCount(all, 10)).toEqual({ count: 1, bytes: 5 })
  })

  test('says how many went and what that freed', () => {
    expect(deletedWords({ deleted: ['a', 'b'], freed_bytes: 5 * 1024 * 1024 })).toBe('Deleted 2 backups, 5.0 MB freed.')
    expect(deletedWords({ deleted: [], freed_bytes: 0 })).toBe('There was nothing to delete.')
  })
})

test.describe('what a row holds', () => {
  test('a database backup: tables, rows, and where the audit log stood', () => {
    expect(backupContents('postgres', entry({ table_count: 52, total_rows: 12_345, audit_tip_sequence: 41 }))).toBe('52 tables, 12,345 rows, audit entry 41')
    expect(backupContents('postgres', entry({ table_count: 52, total_rows: 0, audit_tip_sequence: null }))).toBe('52 tables, 0 rows, audit log empty')
  })

  test('a lake backup: files and rows', () => {
    expect(backupContents('lake', entry({ files: 3, total_rows: 150 }))).toBe('3 files, 150 rows')
  })

  test('an unusable backup says why instead', () => {
    expect(backupContents('postgres', entry({ status: 'incomplete', note: 'the dump file is missing' }))).toBe('the dump file is missing')
    expect(backupContents('postgres', entry({ status: 'incomplete', note: null }))).toBe('not usable')
  })
})

test.describe('restoring to a moment', () => {
  const archive = (over: Partial<WalArchive> = {}): WalArchive => ({
    problem: null, last_archived_wal: '000000010000000000000003', last_archived_at: '2026-12-05T04:30:00Z', segments: 2,
    size_bytes: 33_554_432, restorable_from: '2026-12-04T17:16:00Z', restorable_to: '2026-12-05T04:30:00Z', base_backups: [],
    ...over,
  })

  test('says the span a restore can reach, in India time', () => {
    expect(walArchiveSummary(archive())).toEqual({
      tone: 'ok',
      text: 'To any moment from 4 Dec 2026, 10:46 PM to 5 Dec 2026, 10:00 AM.',
    })
  })

  test('a problem is said as the server put it', () => {
    expect(walArchiveSummary(archive({ problem: 'WAL archiving is off in Postgres' }))).toEqual({ tone: 'warn', text: 'WAL archiving is off in Postgres' })
  })

  test('with no base backup yet there is nothing to replay onto', () => {
    const none = walArchiveSummary(archive({ restorable_from: null, restorable_to: null }))
    expect(none.tone).toBe('warn')
    expect(none.text).toContain('nothing to replay them onto')
  })
})

test.describe('copies off this machine', () => {
  const copy = (over: Partial<BackupCopy> = {}): BackupCopy => ({
    enabled: true, mounted: true, last_pass_at: '2026-12-05T04:35:00Z', problems: [], ...over,
  })

  test('a working copy says when the last pass finished', () => {
    expect(copySummary(copy())).toEqual({ tone: 'ok', text: 'Copied to OneDrive, last on 5 Dec 2026, 10:05 AM.' })
  })

  test('each way it is not happening is said plainly', () => {
    expect(copySummary(null).text).toBe('No copy folder is set up, so the backups exist only on this computer.')
    expect(copySummary(copy({ enabled: false })).text).toContain('switched off')
    expect(copySummary(copy({ mounted: false })).text).toContain('No copy folder is set up')
    expect(copySummary(copy({ problems: ['WAL archive: disk full'] })).text).toBe('The last copy had problems: WAL archive: disk full')
    expect(copySummary(copy({ last_pass_at: null })).tone).toBe('warn')
  })
})
