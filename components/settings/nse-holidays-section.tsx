'use client'

import { useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { useAuth } from '@/components/auth/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { NseSpecialSessions } from '@/components/settings/nse-special-sessions'
import { type HolidayEntry, ApiError, addNseHoliday, getHolidays, removeNseHoliday } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { holidayCounts, yearChoices } from '@/lib/holidays'
import { SETTINGS_SOURCE, holidayDraftProblem } from '@/lib/holiday-settings'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

// The exchange's trading holidays, and where a new year's are entered. The calendar always has the
// fixed-date ones (Republic Day, Independence Day ...); the movable ones (Holi, Eid, Diwali ...) are
// only known once NSE publishes its circular, usually in December, and are added here from it. The
// backtest gate, the Paper Desk's clock, the schedulers and the order checks all read this calendar.

export function NseHolidaysSection() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/nse-holidays')
  const thisYear = Number(todayInIndia(new Date()).slice(0, 4))
  const [year, setYear] = useState(thisYear + 1)
  const calendar = useQuery(`holidays:${year}`, () => getHolidays(year))
  const data = calendar.data?.year === year ? calendar.data : null
  const counts = data ? holidayCounts(data.holidays) : null

  const [day, setDay] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)
  const [removing, setRemoving] = useState<HolidayEntry | null>(null)
  const problem = holidayDraftProblem(day, name)

  async function add() {
    setBusy(true)
    setOutcome(null)
    try {
      const added = await addNseHoliday(day, name)
      setOutcome({ ok: true, text: `${added.name} on ${added.date} is a holiday now.` })
      setDay('')
      setName('')
      const addedYear = Number(added.date.slice(0, 4))
      if (addedYear !== year) setYear(addedYear)
      else await calendar.refresh()
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The holiday was not added.' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="set-block" aria-label="NSE holidays" data-testid="nse-holidays-section">
      <div className="set-block-head">
        <div>
          <h2>NSE holidays</h2>
          <p>
            The days the exchange is shut. Holi, Eid, Diwali and the other movable holidays change every year: add them here from
            NSE&apos;s holiday circular when it is published, usually in December.
          </p>
        </div>
        <label className="set-field opv-year">
          Year
          <select value={year} onChange={(e) => setYear(Number(e.target.value))}>
            {yearChoices(thisYear, year).map((y) => (
              <option key={y} value={y}>{y}</option>
            ))}
          </select>
        </label>
      </div>

      {calendar.error && <ErrorNotice message={`Could not load the holiday calendar: ${calendar.error}`} onRetry={() => void calendar.refresh()} className="mb-3" />}
      {data && !data.calendar_file_covers_year && data.warning && (
        <div role="alert" className="opv-warning" data-testid="holidays-warning">
          <AlertTriangle className="size-4 shrink-0" />
          <p>{data.warning}</p>
        </div>
      )}
      {!data && !calendar.error && <p className="set-inbound-note">Loading the calendar…</p>}

      {data && counts && (
        <>
          <p className="set-inbound-note mb-2">
            {counts.closures} weekday closure{counts.closures === 1 ? '' : 's'} in {year}
            {counts.onWeekend > 0 && `; ${counts.onWeekend} more fall${counts.onWeekend === 1 ? 's' : ''} on a weekend and change nothing`}.
          </p>
          <div className="set-matrix table-scroll">
            <table aria-label={`Trading holidays in ${year}`}>
              <thead>
                <tr><th>Date</th><th>Day</th><th>Holiday</th><th>Listed by</th><th>Effect</th>{canEdit && <th><span className="sr-only">Actions</span></th>}</tr>
              </thead>
              <tbody>
                {data.holidays.map((h) => (
                  <tr key={h.date}>
                    <td className="mono">{h.date}</td>
                    <td>{h.weekday}</td>
                    <td>{h.name ?? 'Holiday (not named in the calendar file)'}</td>
                    <td>{h.source}</td>
                    <td>{h.on_weekend ? 'None: a weekend anyway' : 'Exchange shut'}</td>
                    {canEdit && (
                      <td>
                        {h.source === SETTINGS_SOURCE && (
                          <button className="set-btn set-btn-ghost" disabled={busy} onClick={() => setRemoving(h)} aria-label={`Remove ${h.name ?? h.date}`}>
                            Remove
                          </button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
                {data.holidays.length === 0 && (
                  <tr><td colSpan={canEdit ? 6 : 5} className="p-4 text-center text-xs text-muted-foreground">The calendar lists no holidays for {year}.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}

      {canEdit ? (
        <form
          className="opv-add"
          aria-label="Add a holiday"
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
            Holiday, as the circular names it
            <input value={name} maxLength={80} placeholder="Holi" onChange={(e) => setName(e.target.value)} />
          </label>
          <button className="set-btn set-btn-primary" type="submit" disabled={busy || problem !== null}>
            {busy ? 'Adding…' : 'Add holiday'}
          </button>
          {day !== '' && problem && <small className="opv-hint opv-hint-bad">{problem}</small>}
        </form>
      ) : (
        <p className="set-inbound-note mt-3">Read-only — SystemAdministrator role required to add or remove holidays.</p>
      )}
      {outcome && (
        <p className={outcome.ok ? 'opv-hint mt-2' : 'opv-hint opv-hint-bad mt-2'} role="status">{outcome.text}</p>
      )}

      {data && (
        <NseSpecialSessions
          year={year}
          sessions={data.special_sessions}
          canEdit={canEdit}
          onChanged={async (changedYear) => {
            if (changedYear !== year) setYear(changedYear)
            else await calendar.refresh()
          }}
        />
      )}

      {removing && (
        <ConfirmDialog
          title={`Remove ${removing.name ?? 'this holiday'}`}
          description={`${removing.date} becomes a trading day again for the whole engine: backtests, the Paper Desk and live trading.`}
          confirmLabel="Remove holiday"
          busyLabel="Removing…"
          tone="danger"
          onConfirm={async () => {
            try {
              const removed = await removeNseHoliday(removing.date)
              setOutcome({ ok: true, text: `${removed.date} is a trading day again.` })
            } catch (err) {
              setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The holiday was not removed.' })
            } finally {
              await calendar.refresh()
            }
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  )
}
