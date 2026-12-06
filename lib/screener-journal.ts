// Screener > Journal, with no browser: the add/edit form (times entered in IST), the words for an
// entry's board link, and the month's P&L calendar. The P&L is the server's gross_pnl: the price
// difference times the quantity, before charges. An open trade has none and is never counted as 0.

import type { JournalBoardContext, JournalEntry, JournalEntryRequest, JournalSide } from './api'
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

export type JournalForm = {
  symbol: string
  side: JournalSide
  quantity: string
  enteredAt: string
  entryPrice: string
  exitedAt: string
  exitPrice: string
  tags: string
  notes: string
}
export type JournalFormField = keyof JournalForm

export function emptyForm(now: Date, symbol = ''): JournalForm {
  return {
    symbol,
    side: 'long',
    quantity: '',
    enteredAt: istInputValue(now),
    entryPrice: '',
    exitedAt: '',
    exitPrice: '',
    tags: '',
    notes: '',
  }
}

export function formFromEntry(entry: JournalEntry): JournalForm {
  return {
    symbol: entry.symbol,
    side: entry.side,
    quantity: String(entry.quantity),
    enteredAt: istInputValue(entry.entered_at),
    entryPrice: String(entry.entry_price),
    exitedAt: entry.exited_at ? istInputValue(entry.exited_at) : '',
    exitPrice: entry.exit_price !== null ? String(entry.exit_price) : '',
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
      quantity,
      entered_at: enteredAt as string,
      entry_price: entryPrice as number,
      exited_at: exitedAt,
      exit_price: exitPrice,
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

export type CalendarDay = { day: string; date: number; pnl: number | null; trades: number }
export type PnlCalendar = {
  month: string
  /** Monday first; null pads the days before the 1st and after the last. */
  weeks: (CalendarDay | null)[][]
  total: number | null
  trades: number
  winners: number
  losers: number
}

/** Closed trades by the IST day of their exit: each day's gross P&L and count. A day with no closed
 * trade has no P&L (null), not 0; the month's total is null when nothing closed. */
export function pnlCalendar(entries: Pick<JournalEntry, 'exited_at' | 'gross_pnl'>[], month: string): PnlCalendar {
  const m = MONTH.exec(month)
  const empty: PnlCalendar = { month, weeks: [], total: null, trades: 0, winners: 0, losers: 0 }
  if (!m) return empty
  const year = Number(m[1])
  const monthIndex = Number(m[2]) - 1
  const daysIn = new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate()

  const byDay = new Map<string, { pnl: number; trades: number }>()
  let total = 0
  let trades = 0
  let winners = 0
  let losers = 0
  for (const entry of entries) {
    if (!entry.exited_at || typeof entry.gross_pnl !== 'number') continue
    const day = istDayOf(entry.exited_at)
    if (day.slice(0, 7) !== month) continue
    const cell = byDay.get(day) ?? { pnl: 0, trades: 0 }
    cell.pnl += entry.gross_pnl
    cell.trades += 1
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
    cells.push({ day, date, pnl: cell ? Math.round(cell.pnl * 100) / 100 : null, trades: cell?.trades ?? 0 })
  }
  while (cells.length % 7 !== 0) cells.push(null)
  const weeks: (CalendarDay | null)[][] = []
  for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7))

  return { month, weeks, total: trades > 0 ? Math.round(total * 100) / 100 : null, trades, winners, losers }
}
