'use client'

import { useState } from 'react'
import { Lock, Trash2 } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { FoldedPanel, OutcomeLine, StatusPanel, useWork } from '@/features/settings/parts'
import { ValuePanels } from '@/features/settings/value-panels'
import { type BackupEntry, type BackupKind, type BackupsResponse, type WalArchive, deleteBackup, getBackups, pruneBackups, runPostgresBackup } from '@/lib/api'
import { backupContents, backupHeadline, backupRunSummary, backupSummary, copySummary, deletedWords, formatAge, formatBytes, pruneCount, walArchiveSummary } from '@/lib/backups'
import { many, momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

/** What is backed up and how old the newest is, taking one now, and clearing out the old ones. */
export function Backups() {
  const { role } = useAuth()
  const allowed = can(role, 'GET /api/v1/system/backups')
  const { data, error, refresh } = usePolling(getBackups, { intervalMs: 60_000, enabled: allowed })
  const { busy, outcome, run } = useWork()

  if (!allowed) return <Panel title="Backups"><Empty>Only an administrator can see the backups.</Empty></Panel>
  if (!data) return error ? <ErrorNotice message={`Could not read the backups: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Reading the backup folders…</Empty>
  const headline = backupHeadline(data, new Date())
  const copy = copySummary(data.off_machine_copy)

  return (
    <div className="view" data-testid="backups-section">
      <StatusPanel
        testId="backup-status"
        tone={headline.tone === 'ok' ? copy.tone : headline.tone}
        title={headline.title}
        action={can(role, 'POST /api/v1/system/postgres-backup') && (
          <button
            type="button"
            className="btn btn-primary"
            data-testid="backup-now"
            disabled={busy}
            onClick={() => void run(async () => {
              const made = await runPostgresBackup()
              await refresh()
              return backupRunSummary(made)
            }, 'The backup did not finish.')}
          >
            {busy ? 'Backing up…' : 'Back up now'}
          </button>
        )}
      >
        <p>It happens every night. The newest {data.protected_count} of each kind can never be deleted.</p>
        <p data-testid="copy-summary" data-tone={copy.tone} className={copy.tone === 'ok' ? undefined : 'set-status-problem'}>{copy.text}</p>
        {busy && <p role="status">Copying the database and checking the copy. This can take a few minutes.</p>}
        <OutcomeLine outcome={outcome} testId="backup-result" />
      </StatusPanel>

      <Kind title="Database" what="Trades, settings, accounts and the audit log." kind={data.postgres} data={data} onChanged={refresh} />
      <Kind title="Market data" what="Price history, results and economic figures." kind={data.lake} data={data} onChanged={refresh} />
      {data.wal_archive && <RestoreToAMoment archive={data.wal_archive} />}
      <ValuePanels page="backups" />
      <NotInABackup />
    </div>
  )
}

const KEEP = [3, 5, 7, 10]

function Kind({ title, what, kind, data, onChanged }: { title: string; what: string; kind: BackupKind; data: BackupsResponse; onChanged: () => Promise<void> }) {
  const { role } = useAuth()
  const canDelete = can(role, 'POST /api/v1/system/backups/{kind}/prune')
  const [keep, setKeep] = useState('5')
  const [deleting, setDeleting] = useState<BackupEntry | null>(null)
  const [pruning, setPruning] = useState(false)
  const { outcome, run } = useWork()
  const summary = backupSummary(kind, data.stale_after_hours)
  const usable = kind.backups.filter((b) => b.status === 'ok').length
  const choices = KEEP.filter((n) => n >= data.protected_count && n < usable)
  const chosen = choices.includes(Number(keep)) ? Number(keep) : choices.at(-1)
  const goes = pruneCount(kind, chosen ?? data.protected_count)
  // What came of it is said on the page, once the dialog has closed on a deletion that went through.
  const said = async (work: () => ReturnType<typeof deleteBackup>) => {
    const words = deletedWords(await work())
    await onChanged()
    void run(async () => words, '')
  }

  return (
    <Panel title={title} note={`${what} ${many(kind.backups.length, 'backup')}, ${formatBytes(kind.total_bytes)} in all.`}>
      <div data-testid={`backups-${kind.kind}`} className="bits">
        {summary.tone === 'warn' && <p data-testid={`backup-summary-${kind.kind}`} className="notice-warn" role="alert">{summary.text}</p>}
        <OutcomeLine outcome={outcome} testId={`backup-deleted-${kind.kind}`} />
        {kind.backups.length > 0 && (
          <ScrollBox label={`${title} backups`}>
            <table className="data-table set-backups" aria-label={`${title} backups, newest first`}>
              <thead><tr><th scope="col">Made</th><th scope="col">In it</th><th scope="col" className="num">Size</th><th scope="col"><span className="sr-only">Keep or delete</span></th></tr></thead>
              <tbody>
                {kind.backups.map((b) => (
                  <tr key={b.backup_id} data-testid="backup-row" data-status={b.status} data-protected={b.protected || undefined}>
                    <th scope="row" className="when">{momentShort(b.created_at)}<span className="cell-note">{formatAge(b.age_seconds)}{b.status !== 'ok' && <span className="warn">, unfinished</span>}</span></th>
                    <td title={[b.alembic_revision && `Schema ${b.alembic_revision}`, b.sha256 && `SHA-256 ${b.sha256}`].filter(Boolean).join(', ') || undefined}>
                      {backupContents(kind.kind, b)}
                    </td>
                    <td className="num">{formatBytes(b.size_bytes)}</td>
                    <td className="num">
                      {b.protected ? (
                        <span className="tag tag-small"><Lock aria-hidden="true" /> Protected</span>
                      ) : canDelete ? (
                        <button type="button" className="icon-btn" onClick={() => setDeleting(b)} aria-label={`Delete the backup of ${momentShort(b.created_at)}`}><Trash2 aria-hidden="true" /></button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        )}
        {canDelete && chosen !== undefined && (
          <div className="set-line" role="group" aria-label={`Clear out old ${title.toLowerCase()} backups`}>
            <span>Keep the newest</span>
            <Segments label="How many to keep" value={String(chosen)} options={choices.map((n) => ({ id: String(n), label: String(n) }))} onChange={setKeep} />
            <button type="button" className="btn btn-danger" onClick={() => setPruning(true)}>Delete the rest</button>
          </div>
        )}
      </div>

      {deleting && (
        <ConfirmDialog
          title="Delete this backup?"
          description={`The ${title.toLowerCase()} backup of ${momentShort(deleting.created_at)}, ${formatBytes(deleting.size_bytes)}. It cannot be brought back. Any copy in OneDrive stays.`}
          confirmLabel="Delete it"
          busyLabel="Deleting…"
          tone="danger"
          onConfirm={() => said(() => deleteBackup(kind.kind, deleting.backup_id))}
          onClose={() => setDeleting(null)}
        />
      )}
      {pruning && chosen !== undefined && (
        <ConfirmDialog
          title={`Delete ${many(goes.count, 'backup')}?`}
          description={`Everything but the newest ${chosen} of the ${title.toLowerCase()}, ${formatBytes(goes.bytes)}. They cannot be brought back. Copies in OneDrive stay.`}
          confirmLabel={`Delete ${goes.count}`}
          busyLabel="Deleting…"
          tone="danger"
          onConfirm={() => said(() => pruneBackups(kind.kind, chosen))}
          onClose={() => setPruning(false)}
        />
      )}
    </Panel>
  )
}

/** Every change to the database is kept too, so a restore can stop just before a mistake. */
function RestoreToAMoment({ archive }: { archive: WalArchive }) {
  const summary = walArchiveSummary(archive)
  return (
    <Panel title="Restore to a moment" note="Every change to the database is kept within about five minutes, so a restore can stop just before a mistake.">
      <div className="bits" data-testid="backups-wal">
        <p data-testid="wal-summary" data-tone={summary.tone} className={summary.tone === 'ok' ? undefined : 'notice-warn'} role={summary.tone === 'ok' ? undefined : 'alert'}>{summary.text}</p>
        <details className="set-details">
          <summary>{many(archive.base_backups.length, 'starting point')}, {many(archive.segments, 'file')} of changes, {formatBytes(archive.size_bytes)}</summary>
          <ul className="set-facts">
            {archive.last_archived_at && <li>The last change was kept on {momentShort(archive.last_archived_at)}.</li>}
            {archive.base_backups.map((b) => (
              <li key={b.backup_id} data-status={b.status}>{b.finished_at ? `Starting point of ${momentShort(b.finished_at)}, ${formatBytes(b.size_bytes)}` : `Starting point ${b.backup_id}: ${b.note ?? 'it did not finish'}`}{b.start_wal && <>, from <code>{b.start_wal}</code></>}.</li>
            ))}
            <li>How to do it: <code>docs/runbooks/pitr-restore.md</code>.</li>
          </ul>
        </details>
      </div>
    </Panel>
  )
}

function NotInABackup() {
  return (
    <FoldedPanel title="What no backup holds" note="Read this before you need it: one key has to be kept elsewhere.">
      <ul className="set-facts" data-testid="key-custody">
        <li>The key <code>SECRETS_ENCRYPTION_KEY</code> is in none of them. Without it the saved broker, AI and alert details cannot be read after a restore, and each has to be typed again. Keep a copy off this computer and say so in Settings &gt; Security.</li>
        <li>A database backup holds the signing keys and the scrambled passwords. Guard a copy of it as you would the key.</li>
        <li>The OneDrive copies hold the backups, the changes between them, the agents&rsquo; memory, the audit log and the sealed details. Check now and then that OneDrive is syncing.</li>
        <li>How to restore: <code>docs/runbooks/postgres-restore.md</code>.</li>
      </ul>
    </FoldedPanel>
  )
}
