'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { type ApprovalRequestDto, type SignoffSnapshot, decideApproval, listApprovals } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'
import { useWebSocketChannel } from '@/lib/ws'

// What each sign-off is for. The first is the one in use; the other two are kept so the history of
// the older strategy pipeline (retired December 2026) still reads in words.
const TRANSITIONS: Record<string, string> = {
  orchestrator_go_live: 'going live',
  backtesting_to_papertrading: 'promotion to paper trading',
  papertrading_to_liveeligible: 'live eligibility',
}

export function describeApproval(approval: ApprovalRequestDto): string {
  const what = TRANSITIONS[approval.transition_type] ?? approval.transition_type
  const subject = approval.subject_label ?? `${approval.subject_type} ${approval.subject_id.slice(0, 8)}`
  return `${subject}: ${what}`
}

/** What waits for a decision, and everything decided before: what it was for, who asked, who
 * decided, when, and why. A decided request moves from the first to the second as it is made. */
export function SignOffs({ secondPerson, onDecided }: { secondPerson: boolean; onDecided?: () => void }) {
  const { role } = useAuth()
  const canDecide = can(role, 'POST /api/v1/approvals/{approval_id}/decide')
  const [live, setLive] = useState<SignoffSnapshot | null>(null)
  useWebSocketChannel<SignoffSnapshot>('/ws/sign-off-queue', {}, setLive)
  const all = usePolling(() => listApprovals(), { intervalMs: 15_000 })
  const [deciding, setDeciding] = useState<{ approval: ApprovalRequestDto; approve: boolean } | null>(null)

  // The live queue is the quicker of the two but carries ids only: the list names what each is for.
  const named = new Map((all.data ?? []).map((a) => [a.id, a]))
  const waiting = (live?.approvals ?? (all.data ?? []).filter((a) => a.status === 'pending')).map((a) => named.get(a.id) ?? a)
  const decided = (all.data ?? []).filter((a) => a.status !== 'pending')

  return (
    <>
      <Panel title="Waiting for a decision" note={canDecide ? (secondPerson ? 'A second person decides: not the one who asked.' : 'Whoever asked may decide too: asking a second person is off in Settings.') : 'You can see what waits; an administrator or a risk manager decides.'}>
        {all.error && <ErrorNotice message={`Could not load the sign-offs: ${all.error}`} onRetry={() => void all.refresh()} />}
        {waiting.length === 0 ? <Empty>Nothing is waiting.</Empty> : (
          <ul className="skill-list">
            {waiting.map((a) => (
              <li key={a.id}>
                <div>
                  <b>{describeApproval(a)}</b>
                  <p>Asked for by {a.requested_by_label ?? a.requested_by ?? 'someone not recorded'}, {momentShort(a.created_at)}.{a.reason && ` ${a.reason}`}</p>
                </div>
                {canDecide && (
                  <div className="panel-actions">
                    <button type="button" className="btn btn-primary btn-small" onClick={() => setDeciding({ approval: a, approve: true })}>Approve</button>
                    <button type="button" className="btn btn-small" onClick={() => setDeciding({ approval: a, approve: false })}>Reject</button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel title="Decided before">
        {all.data && decided.length === 0 && <Empty>Nothing has been decided yet.</Empty>}
        {decided.length > 0 && (
          <ScrollBox label="Sign-offs decided before">
            <table className="data-table">
              <thead><tr><th scope="col">Decided</th><th scope="col">For</th><th scope="col">Result</th><th scope="col" className="wide-only">Asked by</th><th scope="col" className="wide-only">Decided by</th></tr></thead>
              <tbody>
                {decided.map((a) => (
                  <tr key={a.id}>
                    <td>{momentShort(a.decided_at)}</td>
                    <th scope="row">{describeApproval(a)}{a.decision_reason && <small className="cell-note">{a.decision_reason}</small>}</th>
                    <td className={a.status === 'approved' ? 'up' : 'down'}>{a.status === 'approved' ? 'Approved' : 'Rejected'}</td>
                    <td className="wide-only">{a.requested_by_label ?? a.requested_by ?? 'Not recorded'}</td>
                    <td className="wide-only">{a.decided_by_label ?? a.decided_by ?? 'Not recorded'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        )}
      </Panel>

      {deciding && (
        <ConfirmDialog
          title={`${deciding.approve ? 'Approve' : 'Reject'}: ${describeApproval(deciding.approval)}`}
          description={deciding.approve ? 'What was asked for may then go ahead. A reason helps whoever reads the history.' : 'The request is closed and nothing changes. Say why, so the person who asked knows what to fix.'}
          confirmLabel={deciding.approve ? 'Approve' : 'Reject'}
          busyLabel="Saving…"
          tone={deciding.approve ? 'default' : 'danger'}
          reason={{ label: 'Reason (optional)', minLength: 0 }}
          onConfirm={async (reason) => {
            try {
              await decideApproval(deciding.approval.id, deciding.approve, reason || undefined)
            } catch (err) {
              throw new Error(messageOf(err, 'The decision was not recorded. Try again.'))
            }
            await all.refresh()
            onDecided?.()
          }}
          onClose={() => setDeciding(null)}
        />
      )}
    </>
  )
}
