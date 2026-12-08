// Screener > Journal, with no browser: the add/edit form (times entered in IST), the words for an
// entry's board link and its charges, and the month's P&L calendar. The P&L is the server's:
// gross_pnl, the price difference times the quantity, and net_pnl, the gross less the charges (the
// contract note's when entered, else the cost model's estimate; gap P1). An open trade has neither
// and is never counted as 0; a closed trade with no charges to take off has no net, and is never
// counted at its gross in a net total.

import type {
  JournalBoardContext,
  JournalEntry,
  JournalEntryRequest,
  JournalInstrument,
  JournalSide,
} from './api'
import { IST_ZONE, formatIstTime, formatScore } from './screener-board'

export const IST_OFFSET = '+05:30'
export const MAX_TAGS = 10
export const MAX_TAG_LENGTH = 32
export const MAX_NOTES_LENGTH = 4000

const IST_PARTS = new Intl.DateTimeFormat('en-CA', {
  timeZone: IST_ZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

/** "2026-12-04T10:03" in IST: what a datetime-local input shows for an ISO time in any zone. */
export function istInputValue(iso: string | Date): string {
  const at = typeof iso === 'string' ? new Date(iso) : iso
  if (Number.isNaN(at.getTime())) return ''
  const parts = Object.fromEntries(IST_PARTS.formatToParts(at).map((p) => [p.type, p.value]))
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`
}

/** "2026-12-04" in IST. */
export function istDayOf(iso: string): string {
  return istInputValue(iso).slice(0, 10)
}

const INPUT_TIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/

/** An input's IST time as an ISO time with its offset, or null when it is not one. */
export function fromIstInput(value: string): string | null {
  const m = INPUT_TIME.exec(value.trim())
  if (!m) return null
  const [, y, mo, d, h, mi] = m.map(Number)
  const check = new Date(Date.UTC(y, mo - 1, d, h, mi))
  if (check.getUTCMonth() !== mo - 1 || check.getUTCDate() !== d || h > 23 || mi > 59) return null
  return `${value.trim()}:00${IST_OFFSET}`
}

export const INSTRUMENT_LABELS: Record<JournalInstrument, string> = {
  equity: 'Cash market (shares)',
  futures: 'Futures',
  options: 'Options (prices are the premium)',
}

export type JournalForm = {
  symbol: string
  side: JournalSide
  instrument: JournalInstrument
  quantity: string
  enteredAt: string
  entryPrice: string
  exitedAt: string
  exitPrice: string
  /** From the contract note, in rupees; empty to use the estimate. */
  actualCharges: string
  tags: string
  notes: string
}
export type JournalFormField = keyof JournalForm

export function emptyForm(now: Date, symbol = ''): JournalForm {
  return {
    symbol,
    side: 'long',
    instrument: 'equity',
    quantity: '',
    enteredAt: istInputValue(now),
    entryPrice: '',
    exitedAt: '',
    exitPrice: '',
    actualCharges: '',
    tags: '',
    notes: '',
  }
}

export function formFromEntry(entry: JournalEntry): JournalForm {
  return {
    symbol: entry.symbol,
    side: entry.side,
    instrument: entry.instrument,
    quantity: String(entry.quantity),
    enteredAt: istInputValue(entry.entered_at),
    entryPrice: String(entry.entry_price),
    exitedAt: entry.exited_at ? istInputValue(entry.exited_at) : '',
    exitPrice: entry.exit_price !== null ? String(entry.exit_price) : '',
    actualCharges: entry.actual_charges !== null ? String(entry.actual_charges) : '',
    tags: entry.tags.join(', '),
    notes: entry.notes,
  }
}

/** Tags as the server keeps them: lower case, spaces as hyphens, no repeats, first spelling first. */
export function parseTags(text: string): string[] {
  const out: string[] = []
  for (const raw of text.split(',')) {
    const tag = raw.trim().toLowerCase().split(/\s+/).filter(Boolean).join('-')
    if (tag && !out.includes(tag)) out.push(tag)
  }
  return out
}

function positive(value: string): number | null {
  if (!/^\s*\d+(\.\d+)?\s*$/.test(value)) return null
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? n : null
}

export type FormCheck =
  | { ok: true; request: JournalEntryRequest }
  | { ok: false; errors: Partial<Record<JournalFormField, string>> }

/** The form checked as the server would, each problem named on its field. */
export function checkForm(form: JournalForm, now: Date): FormCheck {
  const errors: Partial<Record<JournalFormField, string>> = {}
  const symbol = form.symbol.trim().toUpperCase()
  if (!symbol) errors.symbol = 'Enter the symbol.'
  else if (!/^[A-Z0-9&_-]{1,32}$/.test(symbol)) errors.symbol = 'A symbol is letters, digits, & - or _, up to 32.'

  const quantity = /^\s*\d+\s*$/.test(form.quantity) ? Number(form.quantity) : NaN
  if (!Number.isInteger(quantity) || quantity <= 0) errors.quantity = 'A whole number above 0.'

  const entryPrice = positive(form.entryPrice)
  if (entryPrice === null) errors.entryPrice = 'A price above 0.'

  const latest = now.getTime() + 2 * 60_000
  const enteredAt = fromIstInput(form.enteredAt)
  if (enteredAt === null) errors.enteredAt = 'Enter the date and time (IST).'
  else if (new Date(enteredAt).getTime() > latest) errors.enteredAt = 'The entry time is in the future.'

  const hasExitTime = form.exitedAt.trim() !== ''
  const hasExitPrice = form.exitPrice.trim() !== ''
  let exitedAt: string | null = null
  let exitPrice: number | null = null
  if (hasExitTime !== hasExitPrice) {
    if (hasExitTime) errors.exitPrice = 'An exit needs its price too.'
    else errors.exitedAt = 'An exit needs its time too.'
  } else if (hasExitTime) {
    exitedAt = fromIstInput(form.exitedAt)
    exitPrice = positive(form.exitPrice)
    if (exitedAt === null) errors.exitedAt = 'Enter the date and time (IST).'
    else if (new Date(exitedAt).getTime() > latest) errors.exitedAt = 'The exit time is in the future.'
    else if (enteredAt !== null && new Date(exitedAt) < new Date(enteredAt)) errors.exitedAt = 'The exit is before the entry.'
    if (exitPrice === null) errors.exitPrice = 'A price above 0.'
  }

  let actualCharges: number | null = null
  if (form.actualCharges.trim() !== '') {
    actualCharges = /^\s*\d+(\.\d+)?\s*$/.test(form.actualCharges) ? Number(form.actualCharges) : NaN
    if (!Number.isFinite(actualCharges)) errors.actualCharges = 'An amount of 0 or more, or empty to use the estimate.'
  }

  const tags = parseTags(form.tags)
  if (tags.length > MAX_TAGS) errors.tags = `At most ${MAX_TAGS} tags.`
  else if (tags.some((t) => t.length > MAX_TAG_LENGTH)) errors.tags = `A tag is at most ${MAX_TAG_LENGTH} characters.`

  if (form.notes.length > MAX_NOTES_LENGTH) errors.notes = `At most ${MAX_NOTES_LENGTH} characters.`

  if (Object.keys(errors).length > 0) return { ok: false, errors }
  return {
    ok: true,
    request: {
      symbol,
      side: form.side,
      instrument: form.instrument,
      quantity,
      entered_at: enteredAt as string,
      entry_price: entryPrice as number,
      exited_at: exitedAt,
      exit_price: exitPrice,
      actual_charges: actualCharges,
      tags,
      notes: form.notes,
    },
  }
}

const RUPEES = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

/** "+₹575.00", "−₹525.00", "₹0.00"; "Open" for a trade with no exit. */
export function formatPnl(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'Open'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  return `${sign}₹${RUPEES.format(Math.abs(value))}`
}

export function pnlTone(value: number | null | undefined): 'gain' | 'loss' | 'flat' | 'open' {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'open'
  return value > 0 ? 'gain' : value < 0 ? 'loss' : 'flat'
}

const BASIS_WORDS: Record<NonNullable<JournalEntry['charges_estimate']>['basis'], string> = {
  intraday: 'cash, intraday',
  delivery: 'cash, delivery',
  futures: 'futures',
  options: 'options',
}

/** The charges an entry's net takes off, in words: "₹64.16 estimated (cash, intraday)", "₹81.40
 * from the contract note", why there is no estimate, or "Open". */
export function chargesText(
  entry: Pick<JournalEntry, 'exit_price' | 'charges' | 'charges_source' | 'charges_estimate' | 'charges_estimate_note'>,
): string {
  if (entry.charges !== null && entry.charges_source === 'actual') return `₹${RUPEES.format(entry.charges)} from the contract note`
  if (entry.charges !== null && entry.charges_estimate)
    return `₹${RUPEES.format(entry.charges)} estimated (${BASIS_WORDS[entry.charges_estimate.basis]})`
  if (entry.charges_estimate_note) return entry.charges_estimate_note
  return entry.exit_price === null ? 'Open' : 'None'
}

/** Where the stock stood on the board when the trade was entered, in words. */
export function contextText(context: JournalBoardContext | null, note: string | null): string {
  if (!context) return note ?? 'No board linked.'
  const board = `${context.final ? 'final board' : 'board'} of ${formatIstTime(context.as_of)}`
  switch (context.where) {
    case 'bullish':
    case 'bearish':
      return `${context.where === 'bullish' ? 'Bullish' : 'Bearish'} board, rank ${context.rank ?? '—'}, score ${formatScore(context.score)} (${board})`
    case 'off':
      return `On neither board: ${context.reason ?? 'no reason given'} (${board})`
    default:
      return note ?? `Not screened on the ${board}`
  }
}

// ---- the P&L calendar ----

const MONTH = /^(\d{4})-(\d{2})$/

/** "2026-12" for the IST month of `now`. */
export function monthOf(now: Date): string {
  return istInputValue(now).slice(0, 7)
}

export function shiftMonth(month: string, delta: number): string {
  const m = MONTH.exec(month)
  if (!m) return month
  const index = Number(m[1]) * 12 + Number(m[2]) - 1 + delta
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, '0')}`
}

/** The month's first instant and the next month's, IST, for the list's exited_from/exited_to. */
export function monthBounds(month: string): { from: string; to: string } {
  return { from: `${month}-01T00:00:00${IST_OFFSET}`, to: `${shiftMonth(month, 1)}-01T00:00:00${IST_OFFSET}` }
}

const MONTH_LABEL = new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', month: 'long', year: 'numeric' })

export function monthLabel(month: string): string {
  return MONTH.test(month) ? MONTH_LABEL.format(new Date(`${month}-01T00:00:00Z`)) : month
}

/** A day's gross P&L and count; its net only when every trade closed that day has charges to take
 * off (`unpriced` counts those that do not). */
export type CalendarDay = { day: string; date: number; pnl: number | null; net: number | null; unpriced: number; trades: number }
export type PnlCalendar = {
  month: string
  /** Monday first; null pads the days before the 1st and after the last. */
  weeks: (CalendarDay | null)[][]
  total: number | null
  /** The month's net, only when every closed trade has charges to take off. */
  net: number | null
  unpriced: number
  trades: number
  winners: number
  losers: number
}

const cents = (value: number) => Math.round(value * 100) / 100

/** Closed trades by the IST day of their exit: each day's gross and net P&L and count. A day with no
 * closed trade has no P&L (null), not 0; the month's total is null when nothing closed. A net is
 * given only where every trade has one: a trade with no charges is not counted at its gross. Winners
 * and losers are by gross. */
export function pnlCalendar(entries: Pick<JournalEntry, 'exited_at' | 'gross_pnl' | 'net_pnl'>[], month: string): PnlCalendar {
  const m = MONTH.exec(month)
  const empty: PnlCalendar = { month, weeks: [], total: null, net: null, unpriced: 0, trades: 0, winners: 0, losers: 0 }
  if (!m) return empty
  const year = Number(m[1])
  const monthIndex = Number(m[2]) - 1
  const daysIn = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate()

  const byDay = new Map<string, { pnl: number; net: number; unpriced: number; trades: number }>()
  let total = 0
  let net = 0
  let unpriced = 0
  let trades = 0
  let winners = 0
  let losers = 0
  for (const entry of entries) {
    if (!entry.exited_at || typeof entry.gross_pnl !== 'number') continue
    const day = istDayOf(entry.exited_at)
    if (day.slice(0, 7) !== month) continue
    const cell = byDay.get(day) ?? { pnl: 0, net: 0, unpriced: 0, trades: 0 }
    cell.pnl += entry.gross_pnl
    cell.trades += 1
    if (typeof entry.net_pnl === 'number') {
      cell.net += entry.net_pnl
      net += entry.net_pnl
    } else {
      cell.unpriced += 1
      unpriced += 1
    }
    byDay.set(day, cell)
    total += entry.gross_pnl
    trades += 1
    if (entry.gross_pnl > 0) winners += 1
    else if (entry.gross_pnl < 0) losers += 1
  }

  const firstWeekday = (new Date(Date.UTC(year, monthIndex, 1)).getUTCDay() + 6) % 7 // Monday = 0
  const cells: (CalendarDay | null)[] = Array.from({ length: firstWeekday }, () => null)
  for (let date = 1; date <= daysIn; date += 1) {
    const day = `${month}-${String(date).padStart(2, '0')}`
    const cell = byDay.get(day)
    cells.push({
      day,
      date,
      pnl: cell ? cents(cell.pnl) : null,
      net: cell && cell.unpriced === 0 ? cents(cell.net) : null,
      unpriced: cell?.unpriced ?? 0,
      trades: cell?.trades ?? 0,
    })
  }
  while (cells.length % 7 !== 0) cells.push(null)
  const weeks: (CalendarDay | null)[][] = []
  for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7))

  return {
    month,
    weeks,
    total: trades > 0 ? cents(total) : null,
    net: trades > 0 && unpriced === 0 ? cents(net) : null,
    unpriced,
    trades,
    winners,
    losers,
  }
}
