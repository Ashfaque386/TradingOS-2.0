'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { useConsoleState } from '@/components/shell/console-state'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { FoldedPanel, FormDialog, OutcomeLine, TextBox, useWork } from '@/features/settings/parts'
import { useSettingsValues } from '@/features/settings/settings-values'
import {
  type KillSwitchMode,
  type RiskLimitCatalogEntry,
  type RiskLimitChange,
  applyRiskLimitChange,
  checkKillSwitchDrill,
  confirmRiskLimitChange,
  listRiskLimitCatalog,
  listRiskLimitChanges,
  rejectRiskLimitChange,
  stageRiskLimitChange,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { needsSecondPerson } from '@/lib/operating-values'
import { can } from '@/lib/permissions'
import { limitProblem, limitText, typedNumber } from '@/lib/risk-limits'
import { usePolling } from '@/lib/use-polling'

/** The money limits. A change is asked for, agreed and put in force; the second step takes someone else,
 * unless an administrator has turned that off in Settings > Security. Then one person does all three at
 * once, and each is still recorded. */
export function RiskLimits() {
  const { role } = useAuth()
  const canChange = can(role, 'POST /api/v1/risk-limits/stage')
  const secondPerson = needsSecondPerson(useSettingsValues().values)
  const { refresh: refreshFrame } = useConsoleState()
  const { data, error, refresh } = usePolling(
    async () => {
      const [limits, changes] = await Promise.all([listRiskLimitCatalog(), listRiskLimitChanges()])
      return { limits, changes }
    },
    { intervalMs: 30_000 },
  )
  const [changing, setChanging] = useState<RiskLimitCatalogEntry | null>(null)
  const refreshAll = async () => {
    await Promise.all([refresh(), refreshFrame()])
  }

  if (!data) return error ? <ErrorNotice message={`Could not read the risk limits: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Loading the limits…</Empty>
  const waiting = data.changes.filter((c) => c.status === 'staged' || c.status === 'confirmed')
  const settled = data.changes.filter((c) => !waiting.includes(c))
  const limitOf = (change: RiskLimitChange) => data.limits.find((l) => l.name === change.limit_name)

  return (
    <>
      <Panel title="What is in force" note={secondPerson ? 'Changing one takes two people: one asks, someone else agrees.' : 'You can change one on your own: asking a second person is off in Security.'}>
        <ul className="set-rows">
          {data.limits.map((limit) => (
            <li key={limit.name} className="set-row" data-testid={`limit-${limit.name}`}>
              <div className="set-row-text">
                <b>{limit.label}</b>
                {!limit.enforced && <span className="tag tag-small">Not used yet</span>}
                <p>{limit.description}</p>
                {limit.applied && <small>Changed from the app&rsquo;s own.</small>}
              </div>
              <div className="set-row-control">
                <strong className="set-figure">{limitText(limit.effective, limit.unit)}</strong>
                {canChange && <button type="button" className="btn" onClick={() => setChanging(limit)} aria-label={`Change ${limit.label}`}>Change</button>}
              </div>
            </li>
          ))}
        </ul>
      </Panel>

      {waiting.length > 0 && (
        <Panel title="Waiting">
          <ul className="set-rows">
            {waiting.map((change) => <Change key={change.id} change={change} limit={limitOf(change)} canChange={canChange} secondPerson={secondPerson} onChanged={refreshAll} />)}
          </ul>
        </Panel>
      )}

      <Panel title="Past changes">
        {settled.length === 0 ? (
          <Empty>No limit has ever been changed.</Empty>
        ) : (
          <ScrollBox label="Past changes to the limits">
            <ul className="set-rows">
              {settled.map((change) => <Change key={change.id} change={change} limit={limitOf(change)} canChange={canChange} secondPerson={secondPerson} onChanged={refreshAll} />)}
            </ul>
          </ScrollBox>
        )}
      </Panel>

      {canChange && <Drill onRun={refreshFrame} />}
      {changing && <AskForChange limit={changing} secondPerson={secondPerson} onClose={() => setChanging(null)} onAsked={refreshAll} />}
    </>
  )
}

/** What one person asks for. With a second person asked, nothing changes until they agree and it is put in
 * force; without, it is agreed and put in force at once. If that stops half way, the rest waits in the list. */
function AskForChange({ limit, secondPerson, onClose, onAsked }: { limit: RiskLimitCatalogEntry; secondPerson: boolean; onClose: () => void; onAsked: () => Promise<void> }) {
  const [text, setText] = useState('')
  const [reason, setReason] = useState('')
  const value = typedNumber(text)
  const now = `It is ${limitText(limit.effective, limit.unit)} now.`

  return (
    <FormDialog
      title={`Change ${limit.label.toLowerCase()}`}
      description={secondPerson ? `${now} It stays so until a second person agrees and the change is put in force.` : `${now} The new limit is in force as soon as you save it.`}
      problem={limitProblem(limit, value)}
      confirmLabel={secondPerson ? 'Ask for it' : 'Put in force'}
      busyLabel={secondPerson ? 'Asking…' : 'Saving…'}
      failure={secondPerson ? 'That was not asked for.' : 'It was not put in force.'}
      onSubmit={async () => {
        const change = await stageRiskLimitChange(limit.name, value!, reason.trim() || undefined)
        try {
          if (!secondPerson) {
            await confirmRiskLimitChange(change.id)
            await applyRiskLimitChange(change.id)
          }
        } finally {
          await onAsked()
        }
      }}
      onClose={onClose}
    >
      {(busy) => (
        <>
          <TextBox label={`New limit${limit.unit ? ` (${limit.unit})` : ''}`} value={text} onChange={setText} disabled={busy} hint={`Allowed: ${limitText(limit.minimum, limit.unit)} to ${limitText(limit.maximum, limit.unit)}.`} />
          <TextBox label="Reason" value={reason} onChange={setReason} disabled={busy} hint={secondPerson ? 'Kept with the change, for whoever has to agree.' : 'Kept with the change.'} />
        </>
      )}
    </FormDialog>
  )
}

const STATE: Record<string, { tag: string; tone: string }> = {
  staged: { tag: 'Not agreed yet', tone: 'tag-warn' },
  confirmed: { tag: 'Agreed, not in force yet', tone: 'tag-accent' },
  applied: { tag: 'In force', tone: 'tag-up' },
  rejected: { tag: 'Turned down', tone: '' },
}

function Change({ change, limit, canChange, secondPerson, onChanged }: { change: RiskLimitChange; limit: RiskLimitCatalogEntry | undefined; canChange: boolean; secondPerson: boolean; onChanged: () => Promise<void> }) {
  const { user } = useAuth()
  const [rejecting, setRejecting] = useState(false)
  const { busy, outcome, run } = useWork()
  const mine = change.staged_by === user?.id
  const open = change.status === 'staged' || change.status === 'confirmed'
  const state = STATE[change.status] ?? { tag: change.status, tone: '' }
  const label = limit?.label ?? change.limit_name
  const who = (name: string | null, id: string | null) => (!id ? 'someone' : id === user?.id ? 'you' : (name ?? `${id.slice(0, 8)}…`))
  const act = (work: () => Promise<unknown>, failure: string) => run(async () => { await work(); await onChanged() }, failure)

  return (
    <li className="set-row" data-testid="limit-change" data-status={change.status}>
      <div className="set-row-text">
        <b>{label} to {limitText(change.proposed_value, limit?.unit ?? '')}</b>
        <span className={`tag tag-small ${state.tone}`}>{state.tag}</span>
        <p>
          Asked for by {who(change.staged_by_label, change.staged_by)}, {momentShort(change.staged_at)}
          {change.reason ? `: “${change.reason}”` : '.'}
        </p>
        {change.confirmed_by && <p>Agreed by {who(change.confirmed_by_label, change.confirmed_by)}, {momentShort(change.confirmed_at)}.</p>}
        {change.applied_by && <p>Put in force by {who(change.applied_by_label, change.applied_by)}, {momentShort(change.applied_at)}.</p>}
        {change.rejected_by && (
          <p>
            {change.rejected_by === change.staged_by ? 'Taken back' : 'Turned down'} by {who(change.rejected_by_label, change.rejected_by)}, {momentShort(change.rejected_at)}
            {change.rejection_reason ? `: “${change.rejection_reason}”` : '.'}
          </p>
        )}
        <OutcomeLine outcome={outcome} />
      </div>
      {canChange && open && (
        <div className="set-row-control">
          {change.status === 'staged' && (!mine || !secondPerson) && <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void act(() => confirmRiskLimitChange(change.id), 'That was not agreed.')}>Agree</button>}
          {change.status === 'staged' && mine && secondPerson && <small>Someone else has to agree</small>}
          {change.status === 'confirmed' && <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void act(() => applyRiskLimitChange(change.id), 'It was not put in force.')}>Put in force</button>}
          <button type="button" className="btn" disabled={busy} onClick={() => setRejecting(true)}>{mine ? 'Take it back' : 'Turn down'}</button>
        </div>
      )}
      {rejecting && (
        <ConfirmDialog
          title={mine ? 'Take this change back' : 'Turn this change down'}
          description={`Nothing changes: ${label.toLowerCase()} stays as it is. Who did this and why is kept.`}
          confirmLabel={mine ? 'Take it back' : 'Turn it down'}
          tone="danger"
          reason={{ label: 'Reason (optional)', minLength: 0 }}
          onConfirm={async (why) => {
            try {
              await rejectRiskLimitChange(change.id, why || undefined)
            } finally {
              await onChanged()
            }
          }}
          onClose={() => setRejecting(false)}
        />
      )}
    </li>
  )
}

/** The kill switch's own check, run on figures you type. If they breach the limit it really trips. */
function Drill({ onRun }: { onRun: () => Promise<void> | void }) {
  const [equity, setEquity] = useState('')
  const [peak, setPeak] = useState('')
  const [limit, setLimit] = useState('')
  const [mode, setMode] = useState<KillSwitchMode | null>(null)
  const [result, setResult] = useState<string | null>(null)
  const [now, high, own] = [typedNumber(equity), typedNumber(peak), typedNumber(limit)]
  const ready = now !== null && now > 0 && high !== null && high > 0 && (limit.trim() === '' || own !== null)

  async function runOn(which: KillSwitchMode) {
    try {
      const state = await checkKillSwitchDrill(which, { current_equity: now!, peak_equity: high!, ...(own !== null ? { threshold_pct: own } : {}) })
      setResult(
        state.tripped
          ? `The ${which} kill switch has tripped: ${state.trip_reason ?? 'no reason recorded'}. Reset it on Today.`
          : `Within the limit: ${state.last_drawdown_pct?.toFixed(2) ?? 'an unknown'}% below the high. Nothing tripped.`,
      )
    } catch (err) {
      throw new Error(messageOf(err, 'The drill did not run.'))
    }
    await onRun()
  }

  return (
    <FoldedPanel title="Practise a kill switch" note="Runs its check on figures you type. If they breach the limit, the real one trips and stays tripped until it is reset.">
      <div className="fields">
        <TextBox label="Equity now" value={equity} onChange={setEquity} />
        <TextBox label="Highest equity" value={peak} onChange={setPeak} />
        <TextBox label="Limit in % (this once only)" value={limit} onChange={setLimit} placeholder="As in force" />
      </div>
      <div className="set-actions set-after">
        <button type="button" className="btn" disabled={!ready} onClick={() => setMode('paper')}>Practise on paper</button>
        <button type="button" className="btn" disabled={!ready} onClick={() => setMode('live')}>Practise on live</button>
      </div>
      {result && <p className="note" role="status">{result}</p>}
      {mode && (
        <ConfirmDialog
          title={`Practise on the ${mode} kill switch`}
          description={`This judges equity of ${limitText(now ?? 0, '₹')} against a high of ${limitText(high ?? 0, '₹')}. If that breaches the limit, the real ${mode} kill switch trips.`}
          confirmLabel={`Run on ${mode}`}
          tone="danger"
          phrase={`DRILL ${mode.toUpperCase()}`}
          onConfirm={() => runOn(mode)}
          onClose={() => setMode(null)}
        />
      )}
    </FoldedPanel>
  )
}
