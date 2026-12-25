// Settings > NSE calendar: whether a holiday typed into the form is one the server would take. The
// server decides (src/data/nse_holiday_store.py); this lets the form say so before a round trip.

export const FIRST_YEAR = 2020
export const LAST_YEAR = 2040
export const NAME_MAX_LENGTH = 80

/** Why the date and name cannot be added yet, or null when they can. */
export function holidayDraftProblem(day: string, name: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || Number.isNaN(Date.parse(`${day}T00:00:00Z`))) return 'Pick the date.'
  const year = Number(day.slice(0, 4))
  if (year < FIRST_YEAR || year > LAST_YEAR) return `The calendar covers ${FIRST_YEAR} to ${LAST_YEAR}.`
  const cleaned = name.trim().replace(/\s+/g, ' ')
  if (cleaned === '') return 'Give the holiday its name, as NSE’s circular has it.'
  if (cleaned.length > NAME_MAX_LENGTH) return `At most ${NAME_MAX_LENGTH} characters.`
  return null
}

/**
 * Why a special session typed into the form cannot be added yet, or null when it can. Whether the
 * day is a trading day, and whether the session overlaps another, the server says.
 */
export function sessionDraftProblem(day: string, opens: string, closes: string, name: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || Number.isNaN(Date.parse(`${day}T00:00:00Z`))) return 'Pick the date.'
  const year = Number(day.slice(0, 4))
  if (year < FIRST_YEAR || year > LAST_YEAR) return `The calendar covers ${FIRST_YEAR} to ${LAST_YEAR}.`
  const hhmm = /^([01]\d|2[0-3]):[0-5]\d$/
  if (!hhmm.test(opens) || !hhmm.test(closes)) return 'Give the times it opens and closes.'
  if (closes <= opens) return 'A session must end after it starts.'
  const cleaned = name.trim().replace(/\s+/g, ' ')
  if (cleaned === '') return 'Give the session its name, as NSE’s circular has it.'
  if (cleaned.length > NAME_MAX_LENGTH) return `At most ${NAME_MAX_LENGTH} characters.`
  return null
}
