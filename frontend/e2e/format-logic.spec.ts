import { expect, test } from '@playwright/test'
import type { Holidays, MacroCalendar } from '../lib/api'
import { comingUp, holidayOn, shutDays } from '../lib/coming-up'
import { MINUS, change, dayLong, dayMonth, dayNamed, dayShort, daySpan, many, momentShort, plainly, profitShort, profit, results, rupees, tone } from '../lib/format'
import { rupeeTicks, weekStart } from '../lib/journal'

// How figures and days read (lib/format.ts), and what is next on the calendars (lib/coming-up.ts).
// No browser, no backend.

test('rupees read the Indian way, with the sign before the symbol', () => {
  expect([rupees(500000), rupees(-469), rupees(0), rupees(-0.3), rupees(1120.5, 2)]).toEqual(['₹5,00,000', `${MINUS}₹469`, '₹0', '₹0', '₹1,120.50'])
  expect([rupees(null), rupees(undefined), rupees(Number.NaN)]).toEqual(['—', '—', '—'])
  expect([profit(120), profit(-120), profit(0), profit(0.2), profit(null)]).toEqual(['+₹120', `${MINUS}₹120`, '₹0', '₹0', '—'])
})

test('results and changes carry their sign', () => {
  expect([results(0.12), results(-1), results(0), results(0.1, 1), results(null)]).toEqual(['+0.12R', `${MINUS}1.00R`, '0.00R', '+0.1R', '—'])
  expect([change(0.42), change(-1.1), change(null)]).toEqual(['+0.42%', `${MINUS}1.10%`, '—'])
  expect([tone(2), tone(-2), tone(0), tone(null)]).toEqual(['up', 'down', '', ''])
})

test('a small box says a profit in thousands or lakhs, never cut off', () => {
  expect([468.4, -448, 0, -0.4, -999.6, -1234, 9949, 9950, -12345, 99_499, -120_000].map(profitShort)).toEqual(
    ['+468', `${MINUS}448`, '0', '0', `${MINUS}1k`, `${MINUS}1.2k`, '+9.9k', '+10k', `${MINUS}12k`, '+99k', `${MINUS}1.2L`],
  )
})

test('days are named the same in every browser', () => {
  expect([dayShort('2026-09-24'), dayMonth('2026-12-24T10:15:00'), dayNamed('2026-12-24'), dayLong('2026-12-25')]).toEqual(['24 Sep 2026', '24 Dec', 'Thu 24 Dec', 'Friday, 25 December 2026'])
  expect([dayShort('2026-02-30'), dayShort('soon'), dayShort(null)]).toEqual(['—', '—', '—'])
  expect([many(1, 'trade'), many(2, 'trade'), many(1200, 'replay')]).toEqual(['1 trade', '2 trades', '1,200 replays'])
  expect([momentShort('2026-12-21T01:30:00Z'), momentShort('2026-12-20T18:35:00Z'), momentShort('later')]).toEqual(['21 Dec 2026, 7:00 AM', '21 Dec 2026, 12:05 AM', '—'])
  expect([weekStart('2026-12-24'), weekStart('2026-12-21'), weekStart('2026-12-27')]).toEqual(['2026-12-21', '2026-12-21', '2026-12-21'])
})

test('a stretch of days names its year once', () => {
  expect([daySpan('2026-11-12', '2026-12-24'), daySpan('2025-12-31', '2026-01-02'), daySpan('2026-12-24', '2026-12-24'), daySpan(null, '2026-12-24')]).toEqual(['12 Nov to 24 Dec 2026', '31 Dec 2025 to 2 Jan 2026', '24 Dec 2026', '24 Dec 2026'])
})

test('the server\'s own words get this app\'s days and minus signs, and nothing else changes', () => {
  expect(plainly('On 2026-11-12 it lost ₹-304, -0.04R a trade (-5 points).')).toBe(`On 12 Nov 2026 it lost ${MINUS}₹304, ${MINUS}0.04R a trade (${MINUS}5 points).`)
  expect(plainly('order-block, 9:15-3:30, 2026-13-45, x-1')).toBe('order-block, 9:15-3:30, 2026-13-45, x-1')
})

test('a chart of rupees has a few round lines, zero among them', () => {
  expect(rupeeTicks(-950, 180)).toEqual([-750, -500, -250, 0])
  expect(rupeeTicks(-20, 4100)).toEqual([0, 1000, 2000, 3000, 4000])
})

const year = (holidays: Partial<Holidays['holidays'][number]>[], special: unknown[] = []) => ({ holidays, special_sessions: special }) as unknown as Holidays

test('what is coming up: soonest first, without holidays that fall on a weekend', () => {
  const calendars = [
    year([{ date: '2026-12-25', name: 'Christmas', on_weekend: false }]),
    null, // next year's calendar could not be read
    year([{ date: '2027-01-26', name: 'Republic Day', on_weekend: false }, { date: '2027-05-01', name: 'Maharashtra Day', on_weekend: true }], [{ date: '2027-10-29', name: 'Muhurat trading', opens: '18:15', closes: '19:15' }]),
  ]
  const macro = { events: [{ day: '2027-02-05', kind: 'rbi_policy', title: 'RBI rate decision' }, { day: '2026-12-04', kind: 'rbi_policy', title: 'Past' }] } as unknown as MacroCalendar
  expect(comingUp('2026-12-25', calendars, macro)).toEqual([
    { day: '2027-01-26', what: 'Republic Day, market shut' },
    { day: '2027-02-05', what: 'RBI rate decision' },
    { day: '2027-10-29', what: 'Muhurat trading, 18:15 to 19:15' },
  ])
  expect(comingUp('2026-12-25', calendars, macro, 1)).toHaveLength(1)
  expect([holidayOn('2026-12-25', calendars), holidayOn('2026-12-24', calendars)]).toEqual(['Christmas', null])
  expect(shutDays(calendars).has('2027-01-26')).toBe(true)
})
