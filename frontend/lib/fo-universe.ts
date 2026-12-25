// Settings > F&O stocks: the words the page shows for what the server returned. The server decides
// what is listed and where it came from (backend/src/data/fo_universe.py); this only says it.

import type { FoCrossCheck, FoListChange, FoUnderlying, FoUniverse, FoUniverseChange } from '@/lib/api'
import { many, momentShort } from '@/lib/format'

export const LOT_FILE_URL = 'https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv'
export const SECTOR_FILE_URL = 'https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv'

/** `218 stocks and 6 indices`. */
export function howMany(of: Pick<FoUniverse, 'stocks' | 'indices'>): string {
  return `${many(of.stocks, 'stock')} and ${many(of.indices, 'index', 'indices')}`
}

/** A few names, and how many more. */
function named(symbols: string[], most = 8): string {
  const shown = symbols.slice(0, most)
  const rest = symbols.length - shown.length
  return rest > 0 ? `${shown.join(', ')} and ${rest} more` : shown.join(', ')
}

/** When the list was last read, and whether that is done by itself. */
export function listSummary(universe: FoUniverse): string | null {
  if (!universe.loaded) return null
  const daily = universe.fetch === 'on' ? 'The Data ingestion agent reads NSE’s list every morning at 8:20 AM' : 'The daily check is switched off below, so the list changes only when you refresh or load a file'
  return `${daily}. This one is from ${momentShort(universe.list_as_of)}.`
}

/** Which stocks have no sector; null when all of them have one. */
export function sectorSummary(universe: FoUniverse): string | null {
  if (!universe.loaded) return null
  if (!universe.sectors_source) return 'No sectors have been read yet, so no stock has one.'
  const missing = universe.unclassified
  return missing.length === 0 ? null : `${many(missing.length, 'stock has', 'stocks have')} no sector, because NSE’s sector list does not name ${missing.length === 1 ? 'it' : 'them'}: ${named(missing)}.`
}

/** What comparing NSE's list with the broker's own found. */
export function crossCheckSummary(check: FoCrossCheck | null): { ok: boolean; text: string } {
  if (!check) return { ok: true, text: 'It is compared with Upstox’s list when Upstox is connected.' }
  const other = check.source.startsWith('Upstox') ? 'Upstox' : check.source
  if (check.agrees) return { ok: true, text: `It matches ${other}.` }
  const parts: string[] = []
  if (check.missing_there.length) parts.push(`${other} has no futures for ${named(check.missing_there)}`)
  if (check.only_there.length) parts.push(`NSE does not list ${named(check.only_there)}`)
  return { ok: false, text: `It does not match ${other}: ${parts.join('; ')}. The app follows NSE.` }
}

/** What a refresh or a file changed. */
export function changeSummary(change: FoUniverseChange): string {
  const parts: string[] = []
  if (change.added.length) parts.push(`added ${named(change.added)}`)
  if (change.dropped.length) parts.push(`no longer listed: ${named(change.dropped)}`)
  if (parts.length === 0) parts.push('nothing was added or dropped')
  const text = `${howMany(change)}; ${parts.join('; ')}.`
  return change.problems.length ? `${text} Not everything could be read: ${change.problems.join('; ')}.` : text
}

/** `added ABC; no longer listed: XYZ; new lot size for TCS (175 to 225)`. */
export function lastChangeWords(change: FoListChange): string {
  const parts: string[] = []
  if (change.added.length) parts.push(`added ${named(change.added)}`)
  if (change.dropped.length) parts.push(`no longer listed: ${named(change.dropped)}`)
  if (change.lots.length) {
    parts.push(
      change.lots.length <= 5
        ? `new lot size for ${change.lots.map((l) => `${l.symbol} (${l.before.toLocaleString('en-IN')} to ${l.after.toLocaleString('en-IN')})`).join(', ')}`
        : `new lot sizes for ${named(change.lots.map((l) => l.symbol))}`,
    )
  }
  return parts.join('; ')
}

/** The rows whose symbol, name or sector contains `query` (any case); all of them for an empty one. */
export function filterUnderlyings(rows: FoUnderlying[], query: string): FoUnderlying[] {
  const wanted = query.trim().toLowerCase()
  if (!wanted) return rows
  // The sector as the table shows it: "Index" for an index, "No sector" for a stock without one.
  return rows.filter((row) => [row.symbol, row.name, sectorText(row)].some((field) => field.toLowerCase().includes(wanted)))
}

/** `650`; a dash when the file gives none. */
export function lotText(row: FoUnderlying): string {
  return row.lot_size === null ? '—' : row.lot_size.toLocaleString('en-IN')
}

export function sectorText(row: FoUnderlying): string {
  if (row.kind === 'index') return 'Index'
  return row.sector ?? 'No sector'
}
