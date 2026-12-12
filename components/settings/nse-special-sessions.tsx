'use client'

import { useState } from 'react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { type SpecialSessionEntry, ApiError, addNseSpecialSession, removeNseSpecialSession } from '@/lib/api'
import { REGULAR_CLOSES, REGULAR_OPENS, sessionDraftProblem } from '@/lib/holiday-settings'

// Sessions NSE announces outside its regular hours (Muhurat trading on Diwali, a Saturday session for
// a switch-over to its disaster-recovery site), entered from its circular. Only the Screener watches
// the market in them: the order checks and the schedulers keep to the regular hours.

export function NseSpecialSessions({
  year,
  sessions,
  canEdit,
  onChanged,
}: {
  year: number
  sessions: SpecialSessionEntry[]
  canEdit: boolean
  onChanged: (year: number) => Promise<void>
}) {
  const [day, setDay] = useState('')
  const [opens, setOpens] = useState('')
  const [closes, setCloses] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)
  const [removing, setRemoving] = useState<SpecialSessionEntry | null>(null)
  const problem = sessionDraftProblem(day, opens, closes, name)

  async function add() {
    setBusy(true)
    setOutcome(null)
    try {
      const added = await addNseSpecialSession(day, opens, closes, name)
      setOutcome({ ok: true, text: `${added.name} on ${added.date}, ${added.opens} to ${added.closes} IST, is a special session now.` })
      setDay('')
      setOpens('')
      setCloses('')
      setName('')
      await onChanged(Number(added.date.slice(0, 4)))
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The session was not added.' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="mt-6" aria-label="Special sessions" data-testid="nse-special-sessions">
      <h3 className="text-sm font-semibold">Special sessions</h3>
      <p className="set-inbound-note mb-2">
        Sessions outside the regular {REGULAR_OPENS} to {REGULAR_CLOSES} IST that NSE announces by circular, such as Muhurat
        trading on Diwali. The market counts as open in them, at their own hours only: the Screener, the paper engine and
        live trading all run, and every order check (the kill switch, the risk gate, the caps) applies as in the regular
        session.
      </p>
      <div className="set-matrix table-scroll">
        <table aria-label={`Special sessions in ${year}`}>
          <thead>
            <tr><th>Date</th><th>Day</th><th>Hours (IST)</th><th>Session</th><th>Day otherwise</th>{canEdit && <th><span className="sr-only">Actions</span></th>}</tr>
          </thead>
          <tbody>
            {sessions.map((s) => (
              <tr key={`${s.date}T${s.opens}`}>
                <td className="mono">{s.date}</td>
                <td>{s.weekday}</td>
                <td className="mono">{s.opens}–{s.closes}</td>
                <td>{s.name}</td>
                <td>{s.on_closed_day ? 'Closed' : 'A trading day'}</td>
                {canEdit && (
                  <td>
                    <button className="set-btn set-btn-ghost" disabled={busy} onClick={() => setRemoving(s)} aria-label={`Remove ${s.name} on ${s.date}`}>
                      Remove
                    </button>
                  </td>
                )}
              </tr>
            ))}
            {sessions.length === 0 && (
              <tr><td colSpan={canEdit ? 6 : 5} className="p-4 text-center text-xs text-muted-foreground">No special sessions entered for {year}.</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {canEdit && (
        <form
          className="opv-add"
          aria-label="Add a special session"
          onSubmit={(e) => {
            e.preventDefault()
            if (!problem) void add()
          }}
        >
          <label className="set-field">
            Day of the session
            <input type="date" value={day} min="2020-01-01" max="2040-12-31" onChange={(e) => setDay(e.target.value)} />
          </label>
          <label className="set-field">
            Opens (IST)
            <input type="time" value={opens} onChange={(e) => setOpens(e.target.value)} />
          </label>
          <label className="set-field">
            Closes (IST)
            <input type="time" value={closes} onChange={(e) => setCloses(e.target.value)} />
          </label>
          <label className="set-field">
            Session, as the circular names it
            <input value={name} maxLength={80} placeholder="Muhurat trading" onChange={(e) => setName(e.target.value)} />
          </label>
          <button className="set-btn set-btn-primary" type="submit" disabled={busy || problem !== null}>
            {busy ? 'Adding…' : 'Add session'}
          </button>
          {day !== '' && problem && <small className="opv-hint opv-hint-bad">{problem}</small>}
        </form>
      )}
      {outcome && (
        <p className={outcome.ok ? 'opv-hint mt-2' : 'opv-hint opv-hint-bad mt-2'} role="status">{outcome.text}</p>
      )}

      {removing && (
        <ConfirmDialog
          title={`Remove ${removing.name}`}
          description={`The Screener stops watching the market on ${removing.date} from ${removing.opens} to ${removing.closes} IST. Trading hours are not affected.`}
          confirmLabel="Remove session"
          busyLabel="Removing…"
          tone="danger"
          onConfirm={async () => {
            try {
              const removed = await removeNseSpecialSession(removing.date, removing.opens)
              setOutcome({ ok: true, text: `${removed.name} on ${removed.date} is removed.` })
            } catch (err) {
              setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The session was not removed.' })
            } finally {
              await onChanged(year)
            }
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  )
}
