'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { getHolidays } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { dayShort, many } from '@/lib/format'
import { holidayCounts, nextClosure, whenWords, yearChoices } from '@/lib/holidays'
import { useQuery } from '@/lib/use-query'

/**
 * The days the exchange is shut for a holiday, from the same calendar the backtest gate, the Paper
 * Desk's market clock and the order checks read. Its movable holidays (Holi, Eid, Diwali) come from a
 * file kept against the exchange's circular, from NSE's own list, which the app reads every morning, and
 * from those an administrator adds in Settings > NSE calendar. A year none of them covers has those
 * days treated as trading days, and the page says so in the server's words rather than showing a
 * list that looks whole.
 */
export function HolidayCalendar({ year, onYear }: { year: number; onYear: (year: number) => void }) {
  const calendar = useQuery(`holidays:${year}`, () => getHolidays(year))
  const now = new Date()
  const today = todayInIndia(now)
  const thisYear = Number(today.slice(0, 4))
  const data = calendar.data?.year === year ? calendar.data : null
  const counts = data ? holidayCounts(data.holidays) : null
  const next = data && year === thisYear ? nextClosure(data.holidays, today) : null

  return (
    <Panel
      title={`NSE holidays in ${year}`}
      note={
        counts && (
          <>
            {many(counts.closures, 'weekday closure')}
            {counts.onWeekend > 0 && `; ${counts.onWeekend} more on a weekend, which change nothing`}.
            {next && <> Next: <strong>{next.name ?? 'holiday'}</strong>, {next.weekday} {dayShort(next.date)} ({whenWords(next.date, today)}).</>}
          </>
        )
      }
      actions={
        <div className="fields">
          <label>
            Year
            <select value={year} onChange={(e) => onYear(Number(e.target.value))} className="field-box">
              {yearChoices(thisYear, year).map((y) => <option key={y} value={y}>{y}</option>)}
            </select>
          </label>
        </div>
      }
    >
      {calendar.error && <ErrorNotice message={`Could not load the holiday calendar: ${calendar.error}`} onRetry={() => void calendar.refresh()} />}
      {data && !data.calendar_file_covers_year && data.warning && <p role="alert" className="notice-warn">{data.warning}</p>}
      {!data && !calendar.error && <Empty role="status">Loading the calendar…</Empty>}
      {data && (
        <div className="table-wrap" role="region" aria-label="Holidays, scrolls sideways" tabIndex={0}>
          <table className="data-table" aria-label={`Trading holidays in ${year}`}>
            <thead>
              <tr><th scope="col">Date</th><th scope="col">Day</th><th scope="col">Holiday</th><th scope="col">Effect</th><th scope="col">Listed by</th></tr>
            </thead>
            <tbody>
              {data.holidays.map((h) => (
                <tr key={h.date} className={h.on_weekend ? 'row-quiet' : undefined}>
                  <th scope="row">{dayShort(h.date)}</th>
                  <td>{h.weekday}</td>
                  <td>{h.name ?? 'Holiday (not named in the calendar file)'}</td>
                  <td>{h.on_weekend ? 'None: a weekend anyway' : 'Exchange shut'}</td>
                  <td>{h.source}</td>
                </tr>
              ))}
              {data.holidays.length === 0 && <tr><td colSpan={5}>The calendar lists no holidays for {year}.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}
