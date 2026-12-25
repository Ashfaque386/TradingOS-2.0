'use client'

import { ExternalLink } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { type MacroEvent, getMacroCalendar } from '@/lib/api'
import { SOURCE_TAG } from '@/lib/calendars'
import { MACRO_KIND_LABELS, fetchSummary, indicatorLine } from '@/lib/company-data'
import { dayShort } from '@/lib/format'
import { useQuery } from '@/lib/use-query'

// The newest CPI inflation and IIP growth MOSPI has published, RBI's past policy decisions, and the
// upcoming dates read from their sites or entered in Settings > Economic calendar.

export function MacroDates() {
  const macro = useQuery('macro-calendar', getMacroCalendar)
  const data = macro.data
  const upcoming = data?.events.filter((e) => e.upcoming) ?? []
  const past = [...(data?.events.filter((e) => !e.upcoming) ?? [])].reverse()

  return (
    <div className="stack" data-testid="macro-tab">
      {macro.error && <ErrorNotice message={`Could not load the macro calendar: ${macro.error}`} onRetry={() => void macro.refresh()} />}
      {!data && !macro.error && <Empty role="status">Loading…</Empty>}
      {data && (
        <>
          <Panel title="Upcoming" note="The macro agent notes them on the day. They change no trade by themselves.">
            {upcoming.length === 0 ? (
              <p className="empty" data-testid="no-upcoming">No upcoming date is known. They are read every morning, and can be added in Settings &gt; Economic calendar.</p>
            ) : (
              <EventTable events={upcoming} label="Upcoming macro dates" />
            )}
          </Panel>
          <Panel title="Released figures" note={fetchSummary(data.fetch, 'Macro data')}>
            {data.indicators.length === 0 ? (
              <Empty>No figure has been fetched from MOSPI yet.</Empty>
            ) : (
              <ul className="plain-list" data-testid="macro-indicators">
                {data.indicators.map((i) => <li key={i.indicator} className={i.stale ? 'warn' : ''}>{indicatorLine(i)}</li>)}
              </ul>
            )}
          </Panel>
          <Panel title="Recent" note="The last four months.">
            {past.length === 0 ? <Empty>None in the last four months.</Empty> : <EventTable events={past} label="Recent macro dates" />}
          </Panel>
        </>
      )}
    </div>
  )
}

function EventTable({ events, label }: { events: MacroEvent[]; label: string }) {
  return (
    <div className="table-wrap" role="region" aria-label={`${label}, scrolls sideways`} tabIndex={0}>
      <table className="data-table" aria-label={label}>
        <thead>
          <tr><th scope="col">Date</th><th scope="col">What</th><th scope="col">Detail</th><th scope="col">From</th></tr>
        </thead>
        <tbody>
          {events.map((e) => (
            <tr key={e.id}>
              <th scope="row">{dayShort(e.day)}</th>
              <td>{MACRO_KIND_LABELS[e.kind]}</td>
              <td>{e.source_url ? <a className="out-link" href={e.source_url} target="_blank" rel="noreferrer noopener">{e.title} <ExternalLink aria-hidden="true" /></a> : e.title}</td>
              <td>{SOURCE_TAG[e.source]}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
