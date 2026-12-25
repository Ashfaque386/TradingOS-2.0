// Gap G28: how company results, valuation and macro figures read in the console. Pure, so the
// logic spec can pin the wording.
import type { CompanyQuarter, FetchStatus, MacroEventKind, MacroIndicator } from './api'
import { momentShort } from './format'

const CRORE = 10_000_000

/** Rupees as filed (a decimal string) in crore, the way Indian results are read: "₹49,244 cr", with paise only under ₹100 crore. */
export function crore(rupees: string | null): string {
  if (rupees === null) return 'Not filed'
  const value = Number(rupees)
  if (!Number.isFinite(value)) return 'Not filed'
  const cr = value / CRORE
  const digits = Math.abs(cr) < 100 ? 2 : 0
  return `₹${cr.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })} cr`
}

export function rupees(value: string | null, digits = 2): string {
  if (value === null) return '—'
  const n = Number(value)
  return Number.isFinite(n) ? `₹${n.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })}` : '—'
}

export function revenueLabel(quarter: Pick<CompanyQuarter, 'revenue_basis'>): string {
  return quarter.revenue_basis === 'total_income' ? 'Total income (a bank’s results have no revenue line)' : 'Revenue from operations'
}

/** "Jul–Sep 2026" for a quarter. */
const SHORT_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export function quarterName(periodStart: string, periodEnd: string): string {
  // A fixed list: browsers' locale data differ on September ("Sep" or "Sept").
  const month = (iso: string) => SHORT_MONTHS[Number(iso.slice(5, 7)) - 1] ?? iso.slice(5, 7)
  return `${month(periodStart)}–${month(periodEnd)} ${periodEnd.slice(0, 4)}`
}

export function fetchSummary(fetch: FetchStatus, what: string): string {
  if (fetch.status === null) return `${what}: not fetched yet.`
  const when = fetch.completed_at ? momentShort(fetch.completed_at) : 'an unknown time'
  if (fetch.status === 'success') return `${what}: last fetched ${when}.`
  const failed = fetch.failed.length > 0 ? ` (${fetch.failed.join(', ')})` : ''
  return fetch.status === 'partial' ? `${what}: last fetched ${when}; some sources refused${failed}.` : `${what}: the last fetch failed, ${when}${failed}.`
}

export const MACRO_KIND_LABELS: Record<MacroEventKind, string> = {
  rbi_policy: 'RBI policy decision',
  cpi: 'CPI release',
  iip: 'IIP release',
  gdp: 'GDP release',
  other: 'Other',
}

export function indicatorLine(i: MacroIndicator): string {
  const name = i.indicator === 'cpi_inflation' ? 'CPI inflation' : 'IIP growth'
  const month = new Date(`${i.month}-01T00:00:00Z`).toLocaleString('en-GB', { month: 'long', year: 'numeric', timeZone: 'UTC' })
  const old = i.stale ? '. The newest MOSPI has published, and it is old' : ''
  return `${name}: ${Number(i.value_pct).toFixed(2)}% year on year, ${month} (base ${i.base_year})${old}`
}

/** What is wrong with a macro date before it is sent, or null. */
export function macroDraftProblem(day: string, title: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return 'Pick a date.'
  const t = title.trim()
  if (t.length < 3) return 'Say what the date is, in at least 3 characters.'
  if (t.length > 160) return 'Keep it to 160 characters.'
  return null
}
