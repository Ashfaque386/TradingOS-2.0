// What is next on the calendar: the next session, days the exchange is shut, special sessions, and the
// economic dates worth knowing beforehand. No React, no network, no clock (`today` is passed in).

import { MACRO_KIND_LABELS } from './company-data'
import type { Holidays, MacroCalendar } from './api'

export interface ComingUp {
  day: string
  what: string
}

/** The next `most` dated things after `today`, soonest first. A holiday on a weekend changes nothing, so
 * it is left out. */
export function comingUp(today: string, calendars: (Holidays | null)[], macro: MacroCalendar | null, most = 5): ComingUp[] {
  const out: ComingUp[] = []
  for (const calendar of calendars) {
    for (const h of calendar?.holidays ?? []) {
      if (h.date > today && !h.on_weekend) out.push({ day: h.date, what: `${h.name ?? 'Holiday'}, market shut` })
    }
    for (const s of calendar?.special_sessions ?? []) {
      if (s.date > today) out.push({ day: s.date, what: `${s.name}, ${s.opens} to ${s.closes}` })
    }
  }
  for (const e of macro?.events ?? []) {
    if (e.day > today) out.push({ day: e.day, what: e.title || MACRO_KIND_LABELS[e.kind] })
  }
  return out.sort((a, b) => (a.day < b.day ? -1 : a.day > b.day ? 1 : 0)).slice(0, most)
}

/** Why the exchange is shut on `day`, by name; null when the calendar does not list it. */
export function holidayOn(day: string, calendars: (Holidays | null)[]): string | null {
  for (const calendar of calendars) {
    const found = calendar?.holidays.find((h) => h.date === day)
    if (found) return found.name ?? 'Exchange holiday'
  }
  return null
}

/** Every listed closure, for stepping back to the last session. */
export function shutDays(calendars: (Holidays | null)[]): Set<string> {
  return new Set(calendars.flatMap((c) => (c?.holidays ?? []).map((h) => h.date)))
}
