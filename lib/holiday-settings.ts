// Settings > NSE holidays: whether a holiday typed into the form is one the server would take. The
// server decides (src/data/nse_holiday_store.py); this lets the form say so before a round trip.

/** How the calendar labels a holiday entered in Settings (`SOURCE_SETTINGS` on the server). */
export const SETTINGS_SOURCE = 'added in Settings'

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
