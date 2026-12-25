// The Trades screen's arithmetic (the playbooks' paper trades over a period): the totals, each day's
// P&L for the calendar, the equity curve, and the split by playbook and instrument. No React, no
// network, no clock: tested directly (e2e/journal-logic.spec.ts).

import type { OrchestratorTrade } from './api'

export type Period = '7d' | '30d' | '90d' | 'all'
export const PERIODS: { id: Period; label: string; days: number | null }[] = [
  { id: '7d', label: '7 days', days: 7 },
  { id: '30d', label: '30 days', days: 30 },
  { id: '90d', label: '90 days', days: 90 },
  { id: 'all', label: 'All', days: null },
]
export const FIRST_DAY = '2026-01-01'

/** The first day of a period ending `today` ("YYYY-MM-DD"). */
export function periodStart(period: Period, today: string): string {
  const days = PERIODS.find((p) => p.id === period)?.days
  if (!days) return FIRST_DAY
  const d = new Date(`${today}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() - (days - 1))
  return d.toISOString().slice(0, 10)
}

/** A trade's net P&L over what it could lose at its stop, costs included (as the reports count). */
export function rMultiple(t: Pick<OrchestratorTrade, 'net_pnl' | 'details'>): number | null {
  const risk = Number((t.details as { max_loss?: number }).max_loss ?? 0)
  if (t.net_pnl === null || !(risk > 0)) return null
  return t.net_pnl / risk
}

export interface Totals {
  trades: number
  open: number
  won: number
  net: number
  costs: number
  avgR: number | null
  winRate: number | null // 0 to 1
  expectancy: number | null // the average net a closed trade
}

export function totals(trades: OrchestratorTrade[]): Totals {
  const closed = trades.filter((t) => t.status === 'closed')
  const nets = closed.map((t) => t.net_pnl ?? 0)
  const rs = closed.map(rMultiple).filter((r): r is number => r !== null)
  const net = nets.reduce((a, b) => a + b, 0)
  return {
    trades: closed.length,
    open: trades.length - closed.length,
    won: nets.filter((n) => n > 0).length,
    net,
    costs: closed.reduce((a, t) => a + t.costs, 0),
    avgR: rs.length ? rs.reduce((a, b) => a + b, 0) / rs.length : null,
    winRate: closed.length ? nets.filter((n) => n > 0).length / closed.length : null,
    expectancy: closed.length ? net / closed.length : null,
  }
}

/** Each day's closed trades and net P&L, by "YYYY-MM-DD". */
export function byDay(trades: OrchestratorTrade[]): Map<string, { net: number; trades: number }> {
  const out = new Map<string, { net: number; trades: number }>()
  for (const t of trades) {
    if (t.status !== 'closed') continue
    const day = out.get(t.day) ?? { net: 0, trades: 0 }
    day.net += t.net_pnl ?? 0
    day.trades += 1
    out.set(t.day, day)
  }
  return out
}

/** The cumulative net P&L after each closed trade, in the order they closed. */
export function equityCurve(trades: OrchestratorTrade[]): { at: string; symbol: string; equity: number }[] {
  const closed = trades
    .filter((t) => t.status === 'closed' && t.exit_at)
    .sort((a, b) => ((a.exit_at as string) < (b.exit_at as string) ? -1 : 1))
  let equity = 0
  return closed.map((t) => {
    equity += t.net_pnl ?? 0
    return { at: t.exit_at as string, symbol: t.symbol, equity }
  })
}

/** Closed trades grouped by a key (the playbook or the instrument), with their totals. */
export function split(
  trades: OrchestratorTrade[],
  key: (t: OrchestratorTrade) => string,
): { key: string; trades: number; won: number; net: number; avgR: number | null }[] {
  const groups = new Map<string, OrchestratorTrade[]>()
  for (const t of trades.filter((x) => x.status === 'closed')) {
    const k = key(t)
    groups.set(k, [...(groups.get(k) ?? []), t])
  }
  return [...groups.entries()]
    .map(([k, ts]) => {
      const tot = totals(ts)
      return { key: k, trades: tot.trades, won: tot.won, net: tot.net, avgR: tot.avgR }
    })
    .sort((a, b) => b.net - a.net)
}

export interface CalendarMonth {
  label: string // "December 2026"
  weeks: (string | null)[][] // Monday to Friday, "YYYY-MM-DD" or null outside the month
}

/** The months from `from` to `to` (inclusive), each as weeks of weekdays (a trading calendar). */
export function calendarMonths(from: string, to: string): CalendarMonth[] {
  const out: CalendarMonth[] = []
  let y = Number(from.slice(0, 4))
  let m = Number(from.slice(5, 7)) - 1
  const endY = Number(to.slice(0, 4))
  const endM = Number(to.slice(5, 7)) - 1
  while (y < endY || (y === endY && m <= endM)) {
    const first = new Date(Date.UTC(y, m, 1))
    const days = new Date(Date.UTC(y, m + 1, 0)).getUTCDate()
    const weeks: (string | null)[][] = []
    let week: (string | null)[] = [null, null, null, null, null]
    for (let day = 1; day <= days; day++) {
      const d = new Date(Date.UTC(y, m, day))
      const wd = d.getUTCDay() // 0 Sunday .. 6 Saturday
      if (wd === 0 || wd === 6) continue
      week[wd - 1] = d.toISOString().slice(0, 10)
      if (wd === 5) {
        weeks.push(week)
        week = [null, null, null, null, null]
      }
    }
    if (week.some((x) => x !== null)) weeks.push(week)
    out.push({ label: first.toLocaleDateString('en-IN', { month: 'long', year: 'numeric', timeZone: 'UTC' }), weeks })
    m += 1
    if (m === 12) {
      m = 0
      y += 1
    }
  }
  return out
}

/** How strongly a day's P&L is tinted, 0 to 1, against the period's largest day either way. */
export function intensity(net: number, largest: number): number {
  if (!largest) return 0
  return Math.min(1, Math.abs(net) / largest)
}

/** The Monday of `day`'s week. */
export function weekStart(day: string): string {
  const at = new Date(`${day}T00:00:00Z`)
  at.setUTCDate(at.getUTCDate() - ((at.getUTCDay() + 6) % 7))
  return at.toISOString().slice(0, 10)
}

/** Round rupee lines across a chart: at most five, zero always among them. */
export function rupeeTicks(low: number, high: number): number[] {
  const span = high - low || 1
  const unit = 10 ** Math.floor(Math.log10(span / 4))
  const step = [1, 2, 2.5, 5, 10, 20].map((n) => n * unit).find((s) => span / s <= 4.6) ?? unit * 20
  const ticks: number[] = []
  for (let v = Math.ceil(low / step) * step; v <= high + step * 1e-6; v += step) ticks.push(Math.round(v * 100) / 100 + 0)
  return ticks
}
