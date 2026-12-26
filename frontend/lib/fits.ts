import type { FitRow, FitWay } from './api'
import { rupees } from './format'

// Which F&O names one lot fits the money limits, in words (Strategy > Playbooks).

export type FitFilter = 'options' | 'futures' | 'none' | 'all'

export const FIT_FILTERS: readonly { id: FitFilter; label: string }[] = [
  { id: 'options', label: 'An option trade fits' },
  { id: 'futures', label: 'A future fits' },
  { id: 'none', label: 'Neither fits' },
  { id: 'all', label: 'All' },
]

const byOption = (row: FitRow) => row.up.fits || row.down.fits

/** The names of one filter that hold the typed letters, in the order the server gives (by name). */
export function fitRows(rows: readonly FitRow[], filter: FitFilter, typed: string): FitRow[] {
  const wanted = typed.trim().toUpperCase()
  return rows.filter((row) => {
    if (wanted && !row.symbol.includes(wanted)) return false
    if (filter === 'options') return byOption(row)
    if (filter === 'futures') return row.future.fits
    return filter === 'all' || (!byOption(row) && !row.future.fits)
  })
}

/** A cell: what one lot takes when it fits, and that it does not when it does not. The reason is a click away. */
export function fitWords(way: FitWay): string {
  if (!way.fits) return 'No'
  const figure = way.loss ?? way.tied_up
  return figure === null ? 'Fits' : rupees(figure)
}
