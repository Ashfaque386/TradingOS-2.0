'use client'

import { useState } from 'react'
import { ExternalLink, Pencil, Trash2 } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { FormDialog, OutcomeLine, StatusPanel, TextBox, useWork } from '@/features/settings/parts'
import { ValuePanels } from '@/features/settings/value-panels'
import {
  type HolidayEntry,
  type Holidays,
  type SpecialSessionEntry,
  addNseHoliday,
  addNseSpecialSession,
  changeNseHoliday,
  checkNseHolidays,
  getHolidays,
  removeNseHoliday,
  removeNseSpecialSession,
} from '@/lib/api'
import { changesInWords, closuresByMonth, dayNear, holidayTag, nseStatus } from '@/lib/calendars'
import { todayInIndia } from '@/lib/dates'
import { dayNamed, dayShort, many } from '@/lib/format'
import { holidayDraftProblem, sessionDraftProblem } from '@/lib/holiday-settings'
import { holidayCounts, nextClosure, whenWords, yearChoices } from '@/lib/holidays'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** The days the exchange is shut. It follows NSE's own list; a date you add, change or take out is
 * yours from then on. */
export function NseCalendar() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/nse-holidays')
  const today = todayInIndia(new Date())
  const thisYear = Number(today.slice(0, 4))
  // In the last quarter the year that matters is the next one: NSE lists it in December.
  const [year, setYear] = useState(Number(today.slice(5, 7)) >= 10 ? thisYear + 1 : thisYear)
  const calendar = useQuery(`holidays:${year}`, () => getHolidays(year))
  const data = calendar.data?.year === year ? calendar.data : null
  const { busy, outcome, run } = useWork()

  /** Shows the year a changed date is in. */
  async function show(day: string) {
    const its = Number(day.slice(0, 4))
    if (its === year) await calendar.refresh()
    else setYear(its)
  }

  if (!data && calendar.error) return <ErrorNotice message={`Could not load the calendar: ${calendar.error}`} onRetry={() => void calendar.refresh()} />
  const status = data && nseStatus(data.nse)

  return (
    <>
      {data && status && (
        <StatusPanel
          testId="nse-status"
          tone={status.tone}
          title={status.title}
          action={canEdit && (
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => void run(async () => {
                const said = await checkNseHolidays()
                await calendar.refresh()
                return { ok: said.ok, text: said.summary }
              }, 'NSE could not be checked.')}
            >
              {busy ? 'Checking…' : 'Check now'}
            </button>
          )}
        >
          <p>{status.text}</p>
          {data.nse.changed_at && data.nse.changes.length > 0 && <p>The last change was on {dayShort(data.nse.changed_at)}: {changesInWords(data.nse.changes)}.</p>}
          {data.nse.list_url && <p><a className="out-link" href={data.nse.list_url} target="_blank" rel="noreferrer noopener">NSE’s list for {year} <ExternalLink aria-hidden="true" /></a></p>}
          <OutcomeLine outcome={outcome} testId="nse-check-result" />
        </StatusPanel>
      )}
      <Year key={year} year={year} thisYear={thisYear} today={today} data={data} canEdit={canEdit} onYear={setYear} onChanged={show} />
      {data && data.left_out.length > 0 && <LeftOut data={data} canEdit={canEdit} onChanged={calendar.refresh} />}
      {data && <Sessions year={year} data={data} canEdit={canEdit} onChanged={show} />}
      <ValuePanels page="nse-calendar" />
    </>
  )
}

function Year({ year, thisYear, today, data, canEdit, onYear, onChanged }: { year: number; thisYear: number; today: string; data: Holidays | null; canEdit: boolean; onYear: (year: number) => void; onChanged: (day: string) => Promise<void> }) {
  const [editing, setEditing] = useState<HolidayEntry | 'new' | null>(null)
  const [removing, setRemoving] = useState<HolidayEntry | null>(null)
  const counts = data && holidayCounts(data.holidays)
  const next = data && nextClosure(data.holidays, today)

  return (
    <Panel
      title={counts ? `${many(counts.closures, 'weekday')} shut in ${year}` : `The calendar for ${year}`}
      note={next ? `Next: ${next.name ?? 'a holiday'}, ${dayNear(next.date, today)}, ${whenWords(next.date, today)}.` : data && counts!.closures > 0 ? 'None is left this year.' : undefined}
      actions={
        <div className="set-actions">
          <select className="field-box" aria-label="Year" value={year} onChange={(event) => onYear(Number(event.target.value))}>
            {yearChoices(thisYear, year).map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          {canEdit && <button type="button" className="btn" onClick={() => setEditing('new')}>Add a date</button>}
        </div>
      }
    >
      {!data && <Empty role="status">Loading the calendar…</Empty>}
      {data && !data.calendar_file_covers_year && data.warning && <p className="notice-warn" role="alert" data-testid="holidays-warning">{data.warning}</p>}
      {data && (
        <>
          <ol className="set-year" aria-label={`Weekdays shut in each month of ${year}`}>
            {closuresByMonth(data.holidays).map((count, i) => <li key={MONTHS[i]} data-shut={count > 0 || undefined}>{MONTHS[i]} <b>{count === 0 ? '–' : count}</b></li>)}
          </ol>
          {data.holidays.length === 0 ? (
            <Empty>Nothing is listed for {year}.</Empty>
          ) : (
            <ScrollBox label={`Holidays in ${year}`} tall>
              <ul className="set-rows set-dates" data-testid="nse-holidays">
                {data.holidays.map((h) => {
                  const tag = holidayTag(h)
                  const name = h.name ?? 'Holiday'
                  return (
                    <li key={h.date} className="set-row" data-date={h.date}>
                      <div className="set-row-text">
                        <b>{name}</b>
                        <p>{dayNamed(h.date)}{h.on_weekend && ', a weekend, so it changes nothing'}</p>
                      </div>
                      <div className="set-row-control">
                        <span className={`tag tag-small ${tag.tone}`}>{tag.text}</span>
                        {canEdit && h.origin !== 'built_in' && (
                          <>
                            <button type="button" className="icon-btn" onClick={() => setEditing(h)} aria-label={`Change ${name}`}><Pencil aria-hidden="true" /></button>
                            <button type="button" className="icon-btn" onClick={() => setRemoving(h)} aria-label={`Take out ${name}`}><Trash2 aria-hidden="true" /></button>
                          </>
                        )}
                      </div>
                    </li>
                  )
                })}
              </ul>
            </ScrollBox>
          )}
        </>
      )}
      {editing && <HolidayDialog holiday={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={onChanged} />}
      {removing && (
        <ConfirmDialog
          title={`Take out ${removing.name ?? 'this holiday'}?`}
          description={`${dayNamed(removing.date)} ${year} becomes a trading day for the whole app: the desk, the backtests and live trading. The daily check will not bring it back; you can.`}
          confirmLabel="Take it out"
          busyLabel="Taking it out…"
          tone="danger"
          onConfirm={async () => {
            await removeNseHoliday(removing.date)
            await onChanged(removing.date)
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </Panel>
  )
}

function HolidayDialog({ holiday, onClose, onSaved }: { holiday: HolidayEntry | null; onClose: () => void; onSaved: (day: string) => Promise<void> }) {
  const [day, setDay] = useState(holiday?.date ?? '')
  const [name, setName] = useState(holiday?.name ?? '')
  return (
    <FormDialog
      title={holiday ? `Change ${holiday.name ?? 'this holiday'}` : 'Add a holiday'}
      description={holiday ? 'It is yours from then on: the daily check leaves it as you put it.' : 'The exchange is shut that day for the whole app: the desk, the backtests and live trading.'}
      problem={holidayDraftProblem(day, name)}
      confirmLabel={holiday ? 'Save' : 'Add it'}
      busyLabel="Saving…"
      failure="That was not saved."
      onSubmit={async () => {
        const saved = holiday ? await changeNseHoliday(holiday.date, day, name) : await addNseHoliday(day, name)
        await onSaved(saved.date)
      }}
      onClose={onClose}
    >
      {(busy) => (
        <>
          <TextBox type="date" label="Date" value={day} onChange={setDay} disabled={busy} />
          <TextBox label="Holiday" value={name} onChange={setName} disabled={busy} placeholder="Holi" />
        </>
      )}
    </FormDialog>
  )
}

/** Dates somebody took out, which NSE or the calendar file still lists. */
function LeftOut({ data, canEdit, onChanged }: { data: Holidays; canEdit: boolean; onChanged: () => Promise<void> }) {
  const { busy, outcome, run } = useWork()
  return (
    <Panel title="Taken out" note="The app trades on these days. The daily check leaves them out until you put them back.">
      <ul className="set-rows" data-testid="nse-left-out">
        {data.left_out.map((h) => (
          <li key={h.date} className="set-row">
            <div className="set-row-text">
              <b>{h.name}</b>
              <p>{dayNamed(h.date)}, taken out by {h.removed_by}{h.on_nse_list && '. NSE lists it as a holiday'}</p>
            </div>
            {canEdit && (
              <div className="set-row-control">
                <button type="button" className="btn" disabled={busy} aria-label={`Put back ${h.name}`} onClick={() => void run(async () => { await addNseHoliday(h.date, h.name); await onChanged() }, 'It was not put back.')}>Put back</button>
              </div>
            )}
          </li>
        ))}
      </ul>
      <OutcomeLine outcome={outcome} />
    </Panel>
  )
}

/** Trading outside the usual hours, which NSE announces by circular: Muhurat trading, a Saturday switch-over. */
function Sessions({ year, data, canEdit, onChanged }: { year: number; data: Holidays; canEdit: boolean; onChanged: (day: string) => Promise<void> }) {
  const [adding, setAdding] = useState<{ day: string; name: string } | null>(null)
  const [removing, setRemoving] = useState<SpecialSessionEntry | null>(null)
  const muhurat = data.nse.muhurat
  const waiting = muhurat !== null && !data.special_sessions.some((s) => s.date === muhurat)

  return (
    <Panel
      title="Special sessions"
      note="Trading outside 9:15 AM to 3:30 PM, such as Muhurat trading on Diwali. The app treats the market as open then, with every check on orders as usual."
      actions={canEdit && <button type="button" className="btn" onClick={() => setAdding({ day: '', name: '' })}>Add a session</button>}
    >
      {data.special_sessions.length === 0 && !waiting ? (
        <Empty>None is known for {year}.</Empty>
      ) : (
        <ul className="set-rows" data-testid="nse-special-sessions">
          {waiting && (
            <li className="set-row" data-testid="muhurat-waiting">
              <div className="set-row-text">
                <b>Muhurat trading</b>
                <p>{dayNamed(muhurat)}. NSE has not published the hours yet; add them when it does.</p>
              </div>
              <div className="set-row-control">
                <span className="tag tag-small tag-warn">Waiting for NSE</span>
                {canEdit && <button type="button" className="btn" onClick={() => setAdding({ day: muhurat, name: 'Muhurat trading' })}>Add the hours</button>}
              </div>
            </li>
          )}
          {data.special_sessions.map((s) => (
            <li key={`${s.date}T${s.opens}`} className="set-row">
              <div className="set-row-text">
                <b>{s.name}</b>
                <p>{dayNamed(s.date)}, {s.opens} to {s.closes}{s.on_closed_day && '. The exchange is shut the rest of that day'}</p>
              </div>
              {canEdit && (
                <div className="set-row-control">
                  <button type="button" className="icon-btn" onClick={() => setRemoving(s)} aria-label={`Take out ${s.name}, ${dayNamed(s.date)}`}><Trash2 aria-hidden="true" /></button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {adding && <SessionDialog draft={adding} onClose={() => setAdding(null)} onSaved={onChanged} />}
      {removing && (
        <ConfirmDialog
          title={`Take out ${removing.name}?`}
          description={`The app stops treating the market as open on ${dayNamed(removing.date)} from ${removing.opens} to ${removing.closes}: the desk and the Screener do nothing then.`}
          confirmLabel="Take it out"
          busyLabel="Taking it out…"
          tone="danger"
          onConfirm={async () => {
            await removeNseSpecialSession(removing.date, removing.opens)
            await onChanged(removing.date)
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </Panel>
  )
}

function SessionDialog({ draft, onClose, onSaved }: { draft: { day: string; name: string }; onClose: () => void; onSaved: (day: string) => Promise<void> }) {
  const [day, setDay] = useState(draft.day)
  const [name, setName] = useState(draft.name)
  const [opens, setOpens] = useState('')
  const [closes, setCloses] = useState('')
  return (
    <FormDialog
      title="Add a special session"
      description="Copy the day and the hours from NSE’s circular."
      problem={sessionDraftProblem(day, opens, closes, name)}
      confirmLabel="Add it"
      busyLabel="Saving…"
      failure="That was not saved."
      onSubmit={async () => {
        await addNseSpecialSession(day, opens, closes, name)
        await onSaved(day)
      }}
      onClose={onClose}
    >
      {(busy) => (
        <>
          <TextBox type="date" label="Date" value={day} onChange={setDay} disabled={busy} />
          <div className="set-pair">
            <TextBox type="time" label="Opens" value={opens} onChange={setOpens} disabled={busy} />
            <TextBox type="time" label="Closes" value={closes} onChange={setCloses} disabled={busy} />
          </div>
          <TextBox label="Session" value={name} onChange={setName} disabled={busy} placeholder="Muhurat trading" />
        </>
      )}
    </FormDialog>
  )
}
