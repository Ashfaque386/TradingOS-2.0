// How money, results, days and times read, everywhere: ₹5,00,000, −₹469, +0.12R, 24 Dec 2026, 9:15 AM.
// One set of words for one kind of figure, so two pages never write the same number two ways. Nothing
// here reads the clock or the browser's locale (browsers disagree on "Sep" and on minus signs).

export const MINUS = '−'
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

function grouped(value: number, digits: number): string {
  return Math.abs(value).toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** Rounded as it will be shown, so −0.3 at no decimals is ₹0, never −₹0. */
function shown(value: number, digits: number): number {
  const rounded = Number(value.toFixed(digits))
  return rounded === 0 ? 0 : rounded
}

/** `₹5,00,000`, `−₹469`; a dash for a figure that is not known. */
export function rupees(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const x = shown(value, digits)
  return `${x < 0 ? MINUS : ''}₹${grouped(x, digits)}`
}

/** The same with a plus in front of a gain: `+₹120`, `−₹469`, `₹0`. */
export function profit(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return shown(value, digits) > 0 ? `+${rupees(value, digits)}` : rupees(value, digits)
}

/** A profit for a small box, in thousands or lakhs: `+468`, `−1.2k`, `−12k`, `+1.2L`. */
export function profitShort(value: number): string {
  const size = Math.round(Math.abs(value))
  const one = (n: number) => String(Number(n.toFixed(1)))
  const words = size < 1000 ? String(size) : size < 9950 ? `${one(size / 1000)}k` : size < 99_500 ? `${Math.round(size / 1000)}k` : `${one(size / 100_000)}L`
  return `${size === 0 ? '' : value < 0 ? MINUS : '+'}${words}`
}

/** A result against what was risked: `+0.12R`, `−1.00R`. */
export function results(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const x = shown(value, digits)
  return `${x < 0 ? MINUS : x > 0 ? '+' : ''}${Math.abs(x).toFixed(digits)}R`
}

/** A change in percent: `+0.42%`, `−1.10%`. */
export function change(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const x = shown(value, digits)
  return `${x < 0 ? MINUS : x > 0 ? '+' : ''}${Math.abs(x).toFixed(digits)}%`
}

/** 'up', 'down' or '' for a figure that is a gain, a loss or neither (or not known). */
export function tone(value: number | null | undefined): '' | 'up' | 'down' {
  return !value ? '' : value > 0 ? 'up' : 'down'
}

function parts(iso: string): { y: number; m: number; d: number; weekday: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  if (!match) return null
  const [y, m, d] = match.slice(1).map(Number)
  const at = new Date(Date.UTC(y, m - 1, d))
  return at.getUTCMonth() === m - 1 ? { y, m, d, weekday: at.getUTCDay() } : null
}

/** `24 Dec 2026` from a day or a time that starts with one. */
export function dayShort(iso: string | null | undefined): string {
  const p = iso ? parts(iso) : null
  return p ? `${p.d} ${MONTHS[p.m - 1].slice(0, 3)} ${p.y}` : '—'
}

/** `24 Dec`, for a list whose year is plain from what is around it. */
export function dayMonth(iso: string | null | undefined): string {
  const p = iso ? parts(iso) : null
  return p ? `${p.d} ${MONTHS[p.m - 1].slice(0, 3)}` : '—'
}

/** `Thu 24 Dec`. */
export function dayNamed(iso: string | null | undefined): string {
  const p = iso ? parts(iso) : null
  return p ? `${WEEKDAYS[p.weekday].slice(0, 3)} ${p.d} ${MONTHS[p.m - 1].slice(0, 3)}` : '—'
}

/** `Thursday, 24 December 2026`. */
export function dayLong(iso: string | null | undefined): string {
  const p = iso ? parts(iso) : null
  return p ? `${WEEKDAYS[p.weekday]}, ${p.d} ${MONTHS[p.m - 1]} ${p.y}` : '—'
}

/** `12 Nov to 24 Dec 2026`: a stretch of days, or the one day when both ends are the same. */
export function daySpan(first: string | null | undefined, last: string | null | undefined): string {
  const a = first ? parts(first) : null
  const b = last ? parts(last) : null
  if (!a || !b) return dayShort(first ?? last)
  if (a.y === b.y && a.m === b.m && a.d === b.d) return dayShort(last)
  return `${a.y === b.y ? dayMonth(first) : dayShort(first)} to ${dayShort(last)}`
}

/** Words the server wrote, with its days and minus signs as the rest of the app writes them:
 * `2026-11-12` is 12 Nov 2026, `₹-304` is −₹304 and `-0.04R` is −0.04R. */
export function plainly(text: string): string {
  return text
    .replace(/\b\d{4}-\d{2}-\d{2}\b/g, (day) => (parts(day) ? dayShort(day) : day))
    .replace(/₹-(?=\d)/g, `${MINUS}₹`)
    .replace(/(^|[\s(])-(?=\d)/g, `$1${MINUS}`)
}

/** `21 Dec 2026, 7:00 AM` in India time, for a moment the server gives with its zone. */
export function momentShort(iso: string | null | undefined): string {
  const at = iso ? new Date(iso) : null
  if (!at || Number.isNaN(at.getTime())) return '—'
  const india = new Date(at.getTime() + 5.5 * 3_600_000)
  const h = india.getUTCHours()
  return `${dayShort(india.toISOString())}, ${h % 12 === 0 ? 12 : h % 12}:${String(india.getUTCMinutes()).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`
}

/** `7:00 AM` in India time, of a moment; a dash for none. */
export function clockOf(at: Date | null | undefined): string {
  return at ? (momentShort(at.toISOString()).split(', ')[1] ?? '—') : '—'
}

/** `1 trade`, `2 trades`. */
export function many(count: number, one: string, more = `${one}s`): string {
  return `${count.toLocaleString('en-IN')} ${count === 1 ? one : more}`
}
