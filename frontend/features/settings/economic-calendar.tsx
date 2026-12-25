'use client'

import { useState } from 'react'
import { ExternalLink, Pencil, Trash2 } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { FormDialog, OutcomeLine, StatusPanel, TextBox, useWork } from '@/features/settings/parts'
import { ValuePanels } from '@/features/settings/value-panels'
import { type MacroEvent, type MacroEventKind, addMacroEvent, changeMacroEvent, checkMacroDates, getMacroCalendar, removeMacroEvent } from '@/lib/api'
import { SOURCE_TAG, datesStatus, dayNear } from '@/lib/calendars'
import { MACRO_KIND_LABELS, macroDraftProblem } from '@/lib/company-data'
import { todayInIndia } from '@/lib/dates'
import { whenWords } from '@/lib/holidays'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

const KINDS = Object.keys(MACRO_KIND_LABELS) as MacroEventKind[]

/** The coming days that move the market: RBI's decisions and MOSPI's releases, read from their own sites. */
export function EconomicCalendar() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/macro-events')
  const { data, error, refresh } = useQuery('macro-calendar', getMacroCalendar)
  const checking = useWork()
  const putting = useWork()
  const [editing, setEditing] = useState<MacroEvent | 'new' | null>(null)
  const [removing, setRemoving] = useState<MacroEvent | null>(null)

  if (!data) return error ? <ErrorNotice message={`Could not load the calendar: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Loading the calendar…</Empty>
  const today = todayInIndia(new Date())
  const coming = data.events.filter((e) => e.upcoming)
  const next = coming[0]
  const status = datesStatus(data.dates, data.enabled)

  return (
    <>
      <StatusPanel
        testId="macro-status"
        tone={status.tone}
        title={status.title}
        action={canEdit && (
          <button
            type="button"
            className="btn"
            disabled={checking.busy}
            onClick={() => void checking.run(async () => {
              const said = await checkMacroDates()
              await refresh()
              return { ok: said.ok, text: said.summary }
            }, 'The dates could not be checked.')}
          >
            {checking.busy ? 'Checking…' : 'Check now'}
          </button>
        )}
      >
        <p>{status.text}</p>
        <OutcomeLine outcome={checking.outcome} testId="macro-check-result" />
      </StatusPanel>

      <Panel
        title="Coming up"
        note={next ? `Next: ${MACRO_KIND_LABELS[next.kind]}, ${dayNear(next.day, today)}, ${whenWords(next.day, today)}. The Macro agent notes each on its day; none changes a trade by itself.` : undefined}
        actions={canEdit && <button type="button" className="btn" onClick={() => setEditing('new')}>Add a date</button>}
      >
        {coming.length === 0 ? (
          <Empty>No coming date is known.{canEdit && ' Check now, or add one.'}</Empty>
        ) : (
          <ScrollBox label="Coming economic dates" tall>
            <ul className="set-rows set-dates" data-testid="macro-dates">
              {coming.map((e) => (
                <li key={e.id} className="set-row">
                  <div className="set-row-text">
                    <b>{e.title}</b>
                    <p>
                      {e.source === 'settings' && `${MACRO_KIND_LABELS[e.kind]}, `}{dayNear(e.day, today)}
                    </p>
                  </div>
                  <div className="set-row-control">
                    {e.source_url ? (
                      <a className="tag tag-small" href={e.source_url} target="_blank" rel="noreferrer noopener">{SOURCE_TAG[e.source]}<ExternalLink aria-hidden="true" /></a>
                    ) : (
                      <span className="tag tag-small">{SOURCE_TAG[e.source]}</span>
                    )}
                    {canEdit && (
                      <>
                        <button type="button" className="icon-btn" onClick={() => setEditing(e)} aria-label={`Change ${e.title}`}><Pencil aria-hidden="true" /></button>
                        <button type="button" className="icon-btn" onClick={() => setRemoving(e)} aria-label={`Take out ${e.title}`}><Trash2 aria-hidden="true" /></button>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </ScrollBox>
        )}
      </Panel>

      {data.left_out.length > 0 && (
        <Panel title="Taken out" note="The daily check leaves these out until you put them back.">
          <ul className="set-rows" data-testid="macro-left-out">
            {data.left_out.map((e) => (
              <li key={`${e.day}${e.kind}`} className="set-row">
                <div className="set-row-text">
                  <b>{e.title}</b>
                  <p>{MACRO_KIND_LABELS[e.kind]}, {dayNear(e.day, today)}, taken out by {e.removed_by}</p>
                </div>
                {canEdit && (
                  <div className="set-row-control">
                    <button type="button" className="btn" disabled={putting.busy} aria-label={`Put back ${e.title}`} onClick={() => void putting.run(async () => { await addMacroEvent(e.day, e.kind, e.title); await refresh() }, 'It was not put back.')}>Put back</button>
                  </div>
                )}
              </li>
            ))}
          </ul>
          <OutcomeLine outcome={putting.outcome} />
        </Panel>
      )}

      <ValuePanels page="economic-calendar" />

      {editing && <DateDialog event={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={refresh} />}
      {removing && (
        <ConfirmDialog
          title={`Take out ${removing.title}?`}
          description={`The Macro agent will not note it on ${dayNear(removing.day, today)}.${removing.source === 'settings' ? '' : ' The daily check will not bring it back; you can.'}`}
          confirmLabel="Take it out"
          busyLabel="Taking it out…"
          tone="danger"
          onConfirm={async () => {
            await removeMacroEvent(removing.id)
            await refresh()
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </>
  )
}

function DateDialog({ event, onClose, onSaved }: { event: MacroEvent | null; onClose: () => void; onSaved: () => Promise<void> }) {
  const [day, setDay] = useState(event?.day ?? '')
  const [kind, setKind] = useState<MacroEventKind>(event?.kind ?? 'rbi_policy')
  const [title, setTitle] = useState(event?.title ?? '')
  return (
    <FormDialog
      title={event ? 'Change this date' : 'Add a date'}
      description={event ? 'It is yours from then on: the daily check leaves it as you put it.' : 'The Macro agent notes it on the day.'}
      problem={macroDraftProblem(day, title)}
      confirmLabel={event ? 'Save' : 'Add it'}
      busyLabel="Saving…"
      failure="That was not saved."
      onSubmit={async () => {
        await (event ? changeMacroEvent(event.id, day, kind, title.trim()) : addMacroEvent(day, kind, title.trim()))
        await onSaved()
      }}
      onClose={onClose}
    >
      {(busy) => (
        <>
          <TextBox type="date" label="Date" value={day} onChange={setDay} disabled={busy} />
          <div className="set-box">
            <label htmlFor="macro-kind">What it is</label>
            <select id="macro-kind" className="ui-input" value={kind} disabled={busy} onChange={(e) => setKind(e.target.value as MacroEventKind)}>
              {KINDS.map((k) => <option key={k} value={k}>{MACRO_KIND_LABELS[k]}</option>)}
            </select>
          </div>
          <TextBox label="In words" value={title} onChange={setTitle} disabled={busy} placeholder="RBI policy decision, meeting 3 to 5 February" />
        </>
      )}
    </FormDialog>
  )
}
