'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type MacroEvent, type MacroEventKind, ApiError, addMacroEvent, getMacroCalendar, removeMacroEvent } from '@/lib/api'
import { MACRO_KIND_LABELS, macroDraftProblem } from '@/lib/company-data'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

// Gap G28: the upcoming macro dates the macro agent reads. RBI's past policy decisions are read from
// its site, but neither RBI nor MOSPI publishes upcoming dates (the next MPC meeting, CPI, IIP and GDP
// releases) in a form the app can read, so they are entered here from RBI's and MOSPI's published
// calendars. Each change is in the audit log.

const KINDS = Object.keys(MACRO_KIND_LABELS) as MacroEventKind[]

export function MacroCalendarSection() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/macro-events')
  const macro = useQuery('macro-calendar', getMacroCalendar)
  const upcoming = macro.data?.events.filter((e) => e.upcoming) ?? []

  const [day, setDay] = useState('')
  const [kind, setKind] = useState<MacroEventKind>('rbi_policy')
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)
  const [removing, setRemoving] = useState<MacroEvent | null>(null)
  const problem = macroDraftProblem(day, title)

  async function add() {
    setBusy(true)
    setOutcome(null)
    try {
      const added = await addMacroEvent(day, kind, title.trim())
      setOutcome({ ok: true, text: `${MACRO_KIND_LABELS[added.kind]} on ${added.day} is in the calendar.` })
      setDay('')
      setTitle('')
      await macro.refresh()
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The date was not added.' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="set-block" aria-label="Macro calendar" data-testid="macro-calendar-section">
      <div className="set-block-head">
        <div>
          <h2>Macro calendar</h2>
          <p>
            Upcoming dates the macro agent should know: the next RBI policy decision and the CPI, IIP and GDP releases. Add them from RBI&apos;s
            and MOSPI&apos;s published calendars; past RBI decisions are read from RBI&apos;s site by the app itself.
          </p>
        </div>
      </div>

      {macro.error && <ErrorNotice message={`Could not load the calendar: ${macro.error}`} onRetry={() => void macro.refresh()} className="mb-3" />}
      {macro.data && (
        <div className="set-matrix table-scroll">
          <table aria-label="Upcoming macro dates">
            <thead>
              <tr><th>Date</th><th>What</th><th>Detail</th><th>Added by</th>{canEdit && <th><span className="sr-only">Actions</span></th>}</tr>
            </thead>
            <tbody>
              {upcoming.map((e) => (
                <tr key={e.id}>
                  <td className="mono">{e.day}</td>
                  <td>{MACRO_KIND_LABELS[e.kind]}</td>
                  <td>{e.title}</td>
                  <td>{e.source === 'rbi' ? 'RBI' : e.added_by ?? 'unknown'}</td>
                  {canEdit && (
                    <td>
                      {e.source === 'settings' && (
                        <button className="set-btn set-btn-ghost" disabled={busy} onClick={() => setRemoving(e)} aria-label={`Remove ${e.title}`}>
                          Remove
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
              {upcoming.length === 0 && (
                <tr><td colSpan={canEdit ? 5 : 4} className="p-4 text-center text-xs text-muted-foreground">No upcoming date is entered yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {canEdit ? (
        <form
          className="opv-add"
          aria-label="Add a macro date"
          onSubmit={(e) => {
            e.preventDefault()
            if (!problem) void add()
          }}
        >
          <label className="set-field">
            Date
            <input type="date" value={day} min="2020-01-01" max="2040-12-31" onChange={(e) => setDay(e.target.value)} />
          </label>
          <label className="set-field">
            What
            <select value={kind} onChange={(e) => setKind(e.target.value as MacroEventKind)}>
              {KINDS.map((k) => (
                <option key={k} value={k}>{MACRO_KIND_LABELS[k]}</option>
              ))}
            </select>
          </label>
          <label className="set-field">
            Detail
            <input value={title} maxLength={160} placeholder="MPC decision (meeting Feb 4 to 6)" onChange={(e) => setTitle(e.target.value)} />
          </label>
          <button className="set-btn set-btn-primary" type="submit" disabled={busy || problem !== null}>
            {busy ? 'Adding…' : 'Add date'}
          </button>
          {day !== '' && problem && <small className="opv-hint opv-hint-bad">{problem}</small>}
        </form>
      ) : (
        <p className="set-inbound-note mt-3">Read-only — SystemAdministrator role required to add or remove dates.</p>
      )}
      {outcome && <p className={outcome.ok ? 'opv-hint mt-2' : 'opv-hint opv-hint-bad mt-2'} role="status">{outcome.text}</p>}

      {removing && (
        <ConfirmDialog
          title={`Remove ${removing.title}`}
          description={`The macro agent stops seeing ${MACRO_KIND_LABELS[removing.kind].toLowerCase()} on ${removing.day}.`}
          confirmLabel="Remove date"
          busyLabel="Removing…"
          tone="danger"
          onConfirm={async () => {
            try {
              const removed = await removeMacroEvent(removing.id)
              setOutcome({ ok: true, text: `${removed.title} on ${removed.day} is removed.` })
            } catch (err) {
              setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The date was not removed.' })
            } finally {
              await macro.refresh()
            }
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  )
}
