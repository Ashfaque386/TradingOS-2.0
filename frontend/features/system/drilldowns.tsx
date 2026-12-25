'use client'

import { type AuditActorSummary, type AuditTrace, getAuditActorSummary, getAuditTrace } from '@/lib/api'
import { actionWords, actorWords } from '@/lib/activity-feed'
import { actionShares } from '@/lib/audit'
import { many, momentShort } from '@/lib/format'
import { useQuery } from '@/lib/use-query'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Meter, Stat, Stats } from '@/components/ui/figures'
import { Modal } from '@/components/ui/modal'
import { Empty, ScrollBox } from '@/components/ui/panel'
import { EntryDetail } from './entry-detail'

/** Everything the log holds about one thing (an order, a setting, an account), oldest first. */
export function EntityTraceDialog({
  entityId,
  onClose,
  onShowOnly,
}: {
  entityId: string
  onClose: () => void
  /** Narrow the log itself to this and close. */
  onShowOnly: () => void
}) {
  const { data, error, refresh } = useQuery<AuditTrace>(`trace:${entityId}`, () => getAuditTrace(entityId))

  return (
    <Modal wide title={`Everything recorded for ${entityId}`} description={data ? `${many(data.entry_count, 'entry', 'entries')}, oldest first.` : undefined} onClose={onClose}>
      {error && !data && <ErrorNotice message={`Could not load it: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <Empty role="status">Loading…</Empty>}
      {data && (
        <ol className="trail" aria-label={`Entries for ${entityId}`}>
          {data.entries.map((entry) => (
            <li key={entry.id} data-entry={entry.sequence}>
              <b>{actionWords(entry.action)}</b>
              <time dateTime={entry.created_at}>{momentShort(entry.created_at)}, entry {entry.sequence}</time>
              <p>{actorWords(entry.actor)}</p>
              <details className="more"><summary>What was recorded</summary><EntryDetail entry={entry} /></details>
            </li>
          ))}
        </ol>
      )}
      <div className="ui-modal-foot">
        <button type="button" className="btn" onClick={onClose}>Close</button>
        <button type="button" className="btn btn-primary" onClick={onShowOnly}>Show only these in the log</button>
      </div>
    </Modal>
  )
}

/** What one person or part of the app has done: how much, of what kind, and since when. */
export function ActorSummaryDialog({ actor, onClose, onShowOnly }: { actor: string; onClose: () => void; onShowOnly: () => void }) {
  const { data, error, refresh } = useQuery<AuditActorSummary>(`actor:${actor}`, () => getAuditActorSummary(actor))
  const shares = data ? actionShares(data) : []
  const most = shares[0]?.share ?? 1

  return (
    <Modal wide title={actorWords(actor)} description="What the log holds of them." onClose={onClose}>
      {error && !data && <ErrorNotice message={`Could not load it: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <Empty role="status">Loading…</Empty>}
      {data && (
        <div className="bits">
          <Stats label="What the log holds of them">
            <Stat label="Entries">{data.action_count.toLocaleString('en-IN')}</Stat>
            <Stat label="First">{momentShort(data.first_seen)}</Stat>
            <Stat label="Latest">{momentShort(data.last_seen)}</Stat>
          </Stats>
          <ScrollBox label="What they did, most often first">
            <table className="data-table">
              <caption className="sr-only">What they did, most often first</caption>
              <thead><tr><th scope="col">What was done</th><th scope="col" className="num">Times</th><th scope="col" className="num">Share</th></tr></thead>
              <tbody>
                {shares.map((row) => (
                  <tr key={row.action}>
                    <th scope="row">{actionWords(row.action)}<Meter share={row.share / most} /></th>
                    <td className="num" data-count={row.count}>{row.count.toLocaleString('en-IN')}</td>
                    <td className="num">{Math.round(row.share * 100)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        </div>
      )}
      <div className="ui-modal-foot">
        <button type="button" className="btn" onClick={onClose}>Close</button>
        <button type="button" className="btn btn-primary" onClick={onShowOnly}>Show only theirs in the log</button>
      </div>
    </Modal>
  )
}
