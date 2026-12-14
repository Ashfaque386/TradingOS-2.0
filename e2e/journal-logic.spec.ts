import { expect, test } from '@playwright/test'
import type { OrchestratorTrade } from '../lib/api'
import { byDay, calendarMonths, equityCurve, intensity, periodStart, rMultiple, split, totals } from '../lib/journal'

// The Trades screen's arithmetic (lib/journal.ts). No browser, no backend: each case worked out by hand.

function trade(overrides: Partial<OrchestratorTrade>): OrchestratorTrade {
  return {
    id: Math.random().toString(36).slice(2), day: '2026-12-14', mode: 'paper', run_id: null, playbook: 'orb', symbol: 'A',
    side: 'buy', quantity: 10, entry_at: '2026-12-14T10:00:00', entry_price: 100, stop: 98, target: 104, flat_by: '15:10',
    status: 'closed', exit_at: '2026-12-14T10:30:00', exit_price: 104, exit_reason: 'target', gross_pnl: 40, costs: 4,
    net_pnl: 36, mark_price: 104, odds: {}, details: { max_loss: 24 }, instrument: 'equity', contract: null, lot_size: 1,
    legs: [], entry_value: 100, exit_value: 104, mark_value: 104, price_source: null, modelled: false, ...overrides,
  }
}

const won = trade({})
const lost = trade({ symbol: 'B', playbook: 'ob_retest', exit_reason: 'stop', net_pnl: -24, gross_pnl: -20, exit_at: '2026-12-14T11:00:00' })
const nextDay = trade({ symbol: 'C', day: '2026-12-15', net_pnl: 12, exit_at: '2026-12-15T10:00:00', instrument: 'future' })
const open = trade({ symbol: 'D', status: 'open', exit_at: null, exit_price: null, net_pnl: null })

test('a period starts its number of days back, today included', () => {
  expect(periodStart('7d', '2026-12-14')).toBe('2026-12-08')
  expect(periodStart('30d', '2026-12-14')).toBe('2026-11-15')
  expect(periodStart('all', '2026-12-14')).toBe('2026-01-01')
})

test('R is the net over what the trade could lose at its stop', () => {
  expect(rMultiple(won)).toBeCloseTo(1.5)
  expect(rMultiple(lost)).toBeCloseTo(-1)
  expect(rMultiple(open)).toBeNull()
  expect(rMultiple(trade({ details: {} }))).toBeNull()
})

test('the totals count closed trades only', () => {
  const t = totals([won, lost, nextDay, open])
  expect([t.trades, t.open, t.won, t.net, t.costs]).toEqual([3, 1, 2, 24, 12])
  expect(t.winRate).toBeCloseTo(2 / 3)
  expect(t.expectancy).toBeCloseTo(8)
  expect(t.avgR).toBeCloseTo((1.5 - 1 + 0.5) / 3)
  expect(totals([]).winRate).toBeNull()
})

test('each day, the curve and the split', () => {
  const days = byDay([won, lost, nextDay, open])
  expect(days.get('2026-12-14')).toEqual({ net: 12, trades: 2 })
  expect(days.get('2026-12-15')).toEqual({ net: 12, trades: 1 })
  expect(equityCurve([nextDay, lost, won, open]).map((p) => [p.symbol, p.equity])).toEqual([['A', 36], ['B', 12], ['C', 24]])
  expect(split([won, lost, nextDay], (t) => t.playbook).map((r) => [r.key, r.trades, r.won, r.net])).toEqual([['orb', 2, 2, 48], ['ob_retest', 1, 0, -24]])
  expect(split([won, nextDay], (t) => t.instrument).map((r) => r.key)).toEqual(['equity', 'future'])
})

test('the calendar is weekdays only, month by month', () => {
  const months = calendarMonths('2026-11-20', '2026-12-14')
  expect(months.map((m) => m.label)).toEqual(['November 2026', 'December 2026'])
  const dec = months[1]
  expect(dec.weeks[0]).toEqual(['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04'].map((d) => (d.startsWith('2026-12') ? d : null)))
  expect(dec.weeks.at(-1)).toEqual(['2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31', null])
  expect(calendarMonths('2026-12-01', '2027-01-05').map((m) => m.label)).toEqual(['December 2026', 'January 2027'])
  expect([intensity(50, 100), intensity(-200, 100), intensity(5, 0)]).toEqual([0.5, 1, 0])
})
