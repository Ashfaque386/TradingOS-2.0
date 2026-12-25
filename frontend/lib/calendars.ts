// What Settings says about the two calendars that keep themselves up to date: how the last check went,
// and what it changed (e2e/calendars-logic.spec.ts). The server does the checking
// (backend/src/orchestration/calendar_jobs.py).

import type { CalendarChange, FetchStatus, HolidayEntry, MacroEvent, NseCalendarState } from './api'
import { dayNamed, dayShort, momentShort } from './format'

export type CalendarStatus = { tone: 'ok' | 'warn'; title: string; text: string }

const NSE_DAILY = 'The Macro agent checks NSE every morning at 7:50 AM and tells you if a date changes.'
const DATES_DAILY = 'The Macro agent checks RBI and MOSPI every morning at 8:05 AM.'

/** A sentence that ends once, whatever the server ended it with. */
const sentence = (text: string) => `${text.trim().replace(/\.+$/, '')}.`

export function nseStatus(nse: NseCalendarState): CalendarStatus {
  if (!nse.enabled) return { tone: 'warn', title: 'Not checked daily', text: 'The daily check is switched off below, so a new year’s holidays have to be added by hand.' }
  if (nse.problem) {
    const read = nse.read_at ? ` It was last read on ${momentShort(nse.read_at)}.` : ''
    return { tone: 'warn', title: 'NSE’s list could not be read', text: `${sentence(nse.problem)} Nothing below was changed.${read}` }
  }
  if (!nse.checked_at) return { tone: 'warn', title: 'Not checked yet', text: NSE_DAILY }
  return { tone: 'ok', title: 'Up to date', text: `${NSE_DAILY} It last did on ${momentShort(nse.checked_at)}.` }
}

export function datesStatus(dates: FetchStatus, enabled: boolean): CalendarStatus {
  if (!enabled) return { tone: 'warn', title: 'Not checked daily', text: 'The daily check is switched off below, so coming dates have to be added by hand.' }
  if (dates.status === null) return { tone: 'warn', title: 'Not checked yet', text: DATES_DAILY }
  if (dates.status !== 'success') {
    const what = dates.error ? sentence(dates.error) : 'The site did not answer.'
    return { tone: 'warn', title: dates.status === 'partial' ? 'One source could not be read' : 'The dates could not be read', text: `${what} Dates already below stay as they are.` }
  }
  return { tone: 'ok', title: 'Up to date', text: `${DATES_DAILY} It last did on ${momentShort(dates.completed_at)}.` }
}

const DID: Record<CalendarChange['what'], string> = { added: 'added', renamed: 'renamed', dropped: 'taken out' }

/** `Holi added on 22 Mar 2027; Eid-Ul-Fitr taken out of 10 Mar 2027`. */
export function changesInWords(changes: CalendarChange[]): string {
  return changes.map((c) => (c.what === 'dropped' ? `${c.name} ${DID[c.what]} of ${dayShort(c.day)}` : `${c.name} ${DID[c.what]} on ${dayShort(c.day)}`)).join('; ')
}

/** How many weekdays the exchange is shut in each month, January first. */
export function closuresByMonth(holidays: HolidayEntry[]): number[] {
  const months = Array<number>(12).fill(0)
  for (const h of holidays) if (!h.on_weekend) months[Number(h.date.slice(5, 7)) - 1] += 1
  return months
}

/** Where a holiday came from, and whether that is something to look at. */
export function holidayTag(h: HolidayEntry): { text: string; tone: string } {
  if (h.on_nse_list === false) return { text: 'Not on NSE’s list', tone: 'tag-warn' }
  if (h.on_nse_list || h.origin === 'nse') return { text: 'From NSE', tone: '' }
  return { text: h.origin === 'built_in' ? 'Same day every year' : h.origin === 'settings' ? 'Added by hand' : 'From the calendar file', tone: '' }
}

export const SOURCE_TAG: Record<MacroEvent['source'], string> = { rbi: 'From RBI', mospi: 'From MOSPI', settings: 'Added by hand' }

/** `Fri 5 Feb`, with its year when that is not `today`'s. */
export function dayNear(day: string, today: string): string {
  return day.slice(0, 4) === today.slice(0, 4) ? dayNamed(day) : `${dayNamed(day)} ${day.slice(0, 4)}`
}
