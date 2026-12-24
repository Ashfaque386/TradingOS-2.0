'use client'

import { ExternalLink } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type MacroEvent, getMacroCalendar } from '@/lib/api'
import { MACRO_KIND_LABELS, fetchSummary, indicatorLine } from '@/lib/company-data'
import { useQuery } from '@/lib/use-query'

// Gap G28: the newest CPI inflation and IIP growth MOSPI has published, RBI's past policy decisions,
// and the upcoming dates an administrator entered in Settings > Macro calendar (neither RBI nor MOSPI
// publishes those in a form the app can read).

export function MacroTab() {
  const macro = useQuery('macro-calendar', getMacroCalendar)
  const data = macro.data
  const upcoming = data?.events.filter((e) => e.upcoming) ?? []
  const past = [...(data?.events.filter((e) => !e.upcoming) ?? [])].reverse()

  return (
    <div className="space-y-5" data-testid="macro-tab">
      {macro.error && <ErrorNotice message={`Could not load the macro calendar: ${macro.error}`} onRetry={() => void macro.refresh()} />}
      {!data && !macro.error && <p className="set-inbound-note">Loading…</p>}
      {data && (
        <>
          <section aria-label="Released figures">
            <h3 className="mb-1 text-sm font-semibold">Released figures</h3>
            <p className="set-inbound-note mb-2">{fetchSummary(data.fetch, 'Macro data')}</p>
            {data.indicators.length === 0 ? (
              <p className="text-xs text-muted-foreground">No figure has been fetched from MOSPI yet.</p>
            ) : (
              <ul className="space-y-1 text-xs" data-testid="macro-indicators">
                {data.indicators.map((i) => (
                  <li key={i.indicator} className={i.stale ? 'text-amber-300' : ''}>{indicatorLine(i)}</li>
                ))}
              </ul>
            )}
          </section>

          <section aria-label="Upcoming dates">
            <h3 className="mb-1 text-sm font-semibold">Upcoming</h3>
            {upcoming.length === 0 ? (
              <p className="text-xs text-muted-foreground" data-testid="no-upcoming">
                No upcoming date is entered. RBI and MOSPI do not publish them in a form the app can read: an administrator adds them in
                Settings &gt; Macro calendar.
              </p>
            ) : (
              <EventTable events={upcoming} label="Upcoming macro dates" />
            )}
          </section>

          <section aria-label="Recent dates">
            <h3 className="mb-1 text-sm font-semibold">Recent</h3>
            {past.length === 0 ? <p className="text-xs text-muted-foreground">None in the last four months.</p> : <EventTable events={past} label="Recent macro dates" />}
          </section>
        </>
      )}
    </div>
  )
}

function EventTable({ events, label }: { events: MacroEvent[]; label: string }) {
  return (
    <div className="set-matrix table-scroll">
      <table aria-label={label}>
        <thead>
          <tr><th>Date</th><th>What</th><th>Detail</th><th>From</th></tr>
        </thead>
        <tbody>
          {events.map((e) => (
            <tr key={e.id}>
              <td className="mono">{e.day}</td>
              <td>{MACRO_KIND_LABELS[e.kind]}</td>
              <td>
                {e.source_url ? (
                  <a className="inline-flex items-center gap-1 underline" href={e.source_url} target="_blank" rel="noreferrer noopener">
                    {e.title} <ExternalLink className="size-3" />
                  </a>
                ) : (
                  e.title
                )}
              </td>
              <td>{e.source === 'rbi' ? 'RBI' : `Settings (${e.added_by ?? 'unknown'})`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
