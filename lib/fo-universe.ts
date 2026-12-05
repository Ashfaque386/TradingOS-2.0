// Settings > F&O universe: the words the section shows for what the server returned. The server
// decides what is listed and where it came from (backend/src/data/fo_universe.py); this only says it.

import type { FoCrossCheck, FoUnderlying, FoUniverse, FoUniverseChange } from '@/lib/api'
import { indiaStamp } from '@/lib/time'

export const LOT_FILE_URL = 'https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv'
export const SECTOR_FILE_URL = 'https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv'

/** "6 indices and 218 stocks, from NSE fo_mktlots.csv, as of 07 Dec 2026, 08:20:04." */
export function listSummary(universe: FoUniverse): string | null {
  if (!universe.loaded) return null
  const counts = `${universe.indices} ${universe.indices === 1 ? 'index' : 'indices'} and ${universe.stocks} ${universe.stocks === 1 ? 'stock' : 'stocks'}`
  return `${counts}, from ${universe.list_source ?? 'an unrecorded source'}, as of ${indiaStamp(universe.list_as_of)} IST.`
}

/** What is known about sectors: where from, and which stocks have none. */
export function sectorSummary(universe: FoUniverse): string | null {
  if (!universe.loaded) return null
  if (!universe.sectors_source) return 'No sectors loaded yet: every stock is unclassified.'
  const from = `Sectors from ${universe.sectors_source}, as of ${indiaStamp(universe.sectors_as_of)} IST.`
  const missing = universe.unclassified
  if (missing.length === 0) return `${from} Every stock has one.`
  return `${from} ${missing.length} unclassified (not in that file, so not guessed): ${missing.join(', ')}.`
}

/** The cross-check's verdict in words. */
export function crossCheckSummary(check: FoCrossCheck | null): { ok: boolean; text: string } {
  if (!check) return { ok: true, text: 'Not cross-checked: it runs against Upstox’s instrument list when Upstox is connected.' }
  if (check.agrees) return { ok: true, text: `Matches the ${check.source}.` }
  const parts: string[] = []
  if (check.missing_there.length) parts.push(`the ${check.source} has no futures for ${check.missing_there.join(', ')}`)
  if (check.only_there.length) parts.push(`NSE’s list does not have ${check.only_there.join(', ')}`)
  return { ok: false, text: `Disagrees: ${parts.join('; ')}. The Screener follows NSE’s list.` }
}

/** What an upload or a refresh changed. */
export function changeSummary(change: FoUniverseChange): string {
  const parts = [`${change.indices} indices and ${change.stocks} stocks listed`]
  if (change.added.length) parts.push(`added ${change.added.join(', ')}`)
  if (change.dropped.length) parts.push(`no longer listed: ${change.dropped.join(', ')}`)
  parts.push(change.unclassified.length ? `${change.unclassified.length} unclassified` : 'every stock has a sector')
  const text = `${parts.join('; ')}.`
  return change.problems.length ? `${text} Problems: ${change.problems.join('; ')}.` : text
}

/** The rows whose symbol, name or sector contains `query` (any case); all of them for an empty one. */
export function filterUnderlyings(rows: FoUnderlying[], query: string): FoUnderlying[] {
  const wanted = query.trim().toLowerCase()
  if (!wanted) return rows
  // The sector as the table shows it: "Index" for an index, "Unclassified" for a stock without one.
  return rows.filter((row) => [row.symbol, row.name, sectorText(row)].some((field) => field.toLowerCase().includes(wanted)))
}

/** "650 (DEC-26)"; a dash when the file gives none. */
export function lotText(row: FoUnderlying): string {
  if (row.lot_size === null) return '—'
  return row.lot_month ? `${row.lot_size.toLocaleString('en-IN')} (${row.lot_month})` : row.lot_size.toLocaleString('en-IN')
}

/** The sector cell: an index has none; a stock without one is unclassified. */
export function sectorText(row: FoUnderlying): string {
  if (row.kind === 'index') return 'Index'
  return row.sector ?? 'Unclassified'
}
