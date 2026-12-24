import { expect, test } from '@playwright/test'
import type { JournalEntry } from '../lib/api'
import { DEFAULT_ALERT_LEVELS, ALERT_LEVELS } from '../lib/api'
import { SCREENER_VIEWS, screenerViewFor } from '../lib/screener-view'
import {
  chargesText,
  checkForm,
  contextText,
  emptyForm,
  formFromEntry,
  formatPnl,
  fromIstInput,
  istDayOf,
  istInputValue,
  monthBounds,
  monthLabel,
  monthOf,
  parseTags,
  pnlCalendar,
  pnlTone,
  shiftMonth,
} from '../lib/screener-journal'

// Screener > Journal with no browser: IST times in the form, the checks before a save, the words
// for the board link and the charges, and the P&L calendar, gross and net. The trades here are test
// data.

const NOW = new Date('2026-12-04T10:30:00+05:30')

function form(overrides: Partial<ReturnType<typeof emptyForm>> = {}) {
  return { ...emptyForm(NOW), symbol: 'reliance', quantity: '50', entryPrice: '1200.5', enteredAt: '2026-12-04T10:03', ...overrides }
}

function entry(overrides: Partial<JournalEntry> = {}): JournalEntry {
  return {
    id: 'e1',
    symbol: 'RELIANCE',
    side: 'long',
    instrument: 'equity',
    quantity: 50,
    entered_at: '2026-12-04T04:33:00Z',
    entry_price: 1200.5,
    exited_at: null,
    exit_price: null,
    gross_pnl: null,
    actual_charges: null,
    charges_estimate: null,
    charges_estimate_note: null,
    charges: null,
    charges_source: null,
    net_pnl: null,
    tags: ['breakout'],
    notes: '',
    screener_context: null,
    screener_context_note: null,
    created_by: 'pm@example.com',
    updated_by: 'pm@example.com',
    created_at: '2026-12-04T05:00:00Z',
    updated_at: '2026-12-04T05:00:00Z',
    ...overrides,
  }
}

test.describe('IST times', () => {
  test('an ISO time in any zone shows as its IST wall-clock time, and back with +05:30', () => {
    expect(istInputValue('2026-12-04T04:33:00Z')).toBe('2026-12-04T10:03')
    expect(istInputValue('2026-12-04T19:00:00Z')).toBe('2026-12-05T00:30') // past midnight IST
    expect(istDayOf('2026-12-31T18:45:00Z')).toBe('2027-01-01')
    expect(fromIstInput('2026-12-04T10:03')).toBe('2026-12-04T10:03:00+05:30')
    expect(fromIstInput('2026-02-30T10:03')).toBeNull()
    expect(fromIstInput('')).toBeNull()
  })
})

test.describe('the form', () => {
  test('a filled form becomes the request the server takes', () => {
    const checked = checkForm(form({ tags: 'Breakout, order  block, breakout', notes: 'retest' }), NOW)
    expect(checked).toEqual({
      ok: true,
      request: {
        symbol: 'RELIANCE',
        side: 'long',
        instrument: 'equity',
        quantity: 50,
        entered_at: '2026-12-04T10:03:00+05:30',
        entry_price: 1200.5,
        exited_at: null,
        exit_price: null,
        actual_charges: null,
        tags: ['breakout', 'order-block'],
        notes: 'retest',
      },
    })
  })

  test('each problem is named on its own field', () => {
    const checked = checkForm(form({ symbol: '', quantity: '1.5', entryPrice: '0', enteredAt: '2026-12-04T11:00' }), NOW)
    expect(checked.ok).toBe(false)
    if (checked.ok) return
    expect(checked.errors).toEqual({
      symbol: 'Enter the symbol.',
      quantity: 'A whole number above 0.',
      entryPrice: 'A price above 0.',
      enteredAt: 'The entry time is in the future.',
    })
  })

  test('an exit is its time and its price, after the entry', () => {
    const half = checkForm(form({ exitPrice: '1210' }), NOW)
    expect(!half.ok && half.errors).toEqual({ exitedAt: 'An exit needs its time too.' })
    const early = checkForm(form({ exitedAt: '2026-12-04T09:50', exitPrice: '1210' }), NOW)
    expect(!early.ok && early.errors).toEqual({ exitedAt: 'The exit is before the entry.' })
    const closed = checkForm(form({ exitedAt: '2026-12-04T10:20', exitPrice: '1210' }), NOW)
    expect(closed.ok && closed.request.exited_at).toBe('2026-12-04T10:20:00+05:30')
  })

  test('what was traded is sent, and actual charges are an amount of 0 or more, or empty for the estimate', () => {
    const futures = checkForm(form({ instrument: 'futures', actualCharges: ' 81.4 ' }), NOW)
    expect(futures.ok && [futures.request.instrument, futures.request.actual_charges]).toEqual(['futures', 81.4])
    const zero = checkForm(form({ actualCharges: '0' }), NOW)
    expect(zero.ok && zero.request.actual_charges).toBe(0)
    for (const bad of ['-5', 'abc', '1e3']) {
      const checked = checkForm(form({ actualCharges: bad }), NOW)
      expect(!checked.ok && checked.errors).toEqual({ actualCharges: 'An amount of 0 or more, or empty to use the estimate.' })
    }
  })

  test('tags are cleaned as the server cleans them, and bounded', () => {
    expect(parseTags(' Gap Up ,gap up, ,FVG')).toEqual(['gap-up', 'fvg'])
    const many = checkForm(form({ tags: Array.from({ length: 11 }, (_, i) => `t${i}`).join(',') }), NOW)
    expect(!many.ok && many.errors.tags).toBe('At most 10 tags.')
  })

  test('an entry opens in the form as it was entered, times in IST', () => {
    const closed = entry({ exited_at: '2026-12-04T08:40:00Z', exit_price: 1212, tags: ['a', 'b'], instrument: 'options', actual_charges: 70 })
    expect(formFromEntry(closed)).toEqual({
      symbol: 'RELIANCE',
      side: 'long',
      instrument: 'options',
      quantity: '50',
      enteredAt: '2026-12-04T10:03',
      entryPrice: '1200.5',
      exitedAt: '2026-12-04T14:10',
      exitPrice: '1212',
      actualCharges: '70',
      tags: 'a, b',
      notes: '',
    })
  })
})

test.describe('words', () => {
  test('P&L is signed, in rupees, and an open trade is Open, never 0', () => {
    expect(formatPnl(575)).toBe('+₹575.00')
    expect(formatPnl(-1525.5)).toBe('−₹1,525.50')
    expect(formatPnl(0)).toBe('₹0.00')
    expect(formatPnl(null)).toBe('Open')
    expect([pnlTone(1), pnlTone(-1), pnlTone(0), pnlTone(null)]).toEqual(['gain', 'loss', 'flat', 'open'])
  })

  test('the charges say what they are: the contract note, an estimate and its basis, or why there is none', () => {
    const estimate = { basis: 'intraday' as const, brokerage: 36.19, stt: 15.15, exchange_txn_charges: 3.7, sebi_fee: 0.12, stamp_duty: 1.8, gst: 7.2, total: 64.16 }
    const closed = { exit_price: 1212, charges_estimate: estimate, charges_estimate_note: null }
    expect(chargesText({ ...closed, charges: 64.16, charges_source: 'estimated' })).toBe('₹64.16 estimated (cash, intraday)')
    expect(chargesText({ ...closed, charges: 1081.4, charges_source: 'actual' })).toBe('₹1,081.40 from the contract note')
    const note = 'A short in the cash market cannot be held overnight, so no cash-market charges apply: choose futures or options, or enter the actual charges.'
    expect(chargesText({ exit_price: 1190, charges: null, charges_source: null, charges_estimate: null, charges_estimate_note: note })).toBe(note)
    expect(chargesText({ exit_price: null, charges: null, charges_source: null, charges_estimate: null, charges_estimate_note: null })).toBe('Open')
  })

  test('the board link says where the stock stood, or why there is none', () => {
    const base = { as_of: '2026-12-04T10:03:00+05:30', day: '2026-12-04', final: false, rank: null, score: null, reason: null }
    expect(contextText({ ...base, where: 'bullish', rank: 2, score: 64.5 }, null)).toBe('Bullish board, rank 2, score 65 (board of 10:03 IST)')
    expect(contextText({ ...base, final: true, where: 'off', reason: 'no clear direction' }, null)).toBe(
      'On neither board: no clear direction (final board of 10:03 IST)',
    )
    expect(contextText({ ...base, where: 'absent' }, 'ZZZ was not screened on that board.')).toBe('ZZZ was not screened on that board.')
    expect(contextText(null, 'No Screener board was kept for 10:03 IST on 04 Dec 2026 or earlier that day.')).toBe(
      'No Screener board was kept for 10:03 IST on 04 Dec 2026 or earlier that day.',
    )
  })
})

test.describe('the P&L calendar', () => {
  test('months move across a year and bound the list in IST', () => {
    expect(monthOf(new Date('2026-12-31T19:00:00Z'))).toBe('2027-01')
    expect(shiftMonth('2026-12', 1)).toBe('2027-01')
    expect(shiftMonth('2027-01', -1)).toBe('2026-12')
    expect(monthBounds('2026-12')).toEqual({ from: '2026-12-01T00:00:00+05:30', to: '2027-01-01T00:00:00+05:30' })
    expect(monthLabel('2026-12')).toBe('December 2026')
  })

  test('closed trades add up by the IST day of their exit; open trades and other months are left out', () => {
    const cal = pnlCalendar(
      [
        { exited_at: '2026-12-04T08:40:00Z', gross_pnl: 575, net_pnl: 510.84 },
        { exited_at: '2026-12-04T09:00:00Z', gross_pnl: -100.25, net_pnl: -120.25 },
        { exited_at: '2026-11-30T19:00:00Z', gross_pnl: 50, net_pnl: 30 }, // 1 Dec 00:30 IST
        { exited_at: '2026-12-31T19:00:00Z', gross_pnl: 999, net_pnl: 990 }, // 1 Jan IST: next month
        { exited_at: null, gross_pnl: null, net_pnl: null },
      ],
      '2026-12',
    )
    expect(cal.trades).toBe(3)
    expect([cal.winners, cal.losers]).toEqual([2, 1])
    expect(cal.total).toBe(524.75)
    expect([cal.net, cal.unpriced]).toEqual([420.59, 0])
    // 1 Dec 2026 is a Tuesday: Monday is padding.
    expect(cal.weeks[0][0]).toBeNull()
    expect(cal.weeks[0][1]).toEqual({ day: '2026-12-01', date: 1, pnl: 50, net: 30, unpriced: 0, trades: 1 })
    const fourth = cal.weeks.flat().find((d) => d?.day === '2026-12-04')
    expect(fourth).toEqual({ day: '2026-12-04', date: 4, pnl: 474.75, net: 390.59, unpriced: 0, trades: 2 })
    expect(cal.weeks.flat().find((d) => d?.day === '2026-12-05')?.pnl).toBeNull()
    expect(cal.weeks.every((w) => w.length === 7)).toBe(true)
    expect(cal.weeks.flat().filter(Boolean)).toHaveLength(31)
  })

  test('a trade with no charges to take off is never counted at its gross in a net: the day and month have none', () => {
    const cal = pnlCalendar(
      [
        { exited_at: '2026-12-04T08:40:00Z', gross_pnl: 575, net_pnl: 510.84 },
        { exited_at: '2026-12-07T04:10:00Z', gross_pnl: 525, net_pnl: null }, // an overnight cash short
      ],
      '2026-12',
    )
    expect([cal.total, cal.net, cal.unpriced]).toEqual([1100, null, 1])
    const days = cal.weeks.flat()
    expect(days.find((d) => d?.day === '2026-12-04')?.net).toBe(510.84)
    expect(days.find((d) => d?.day === '2026-12-07')).toMatchObject({ pnl: 525, net: null, unpriced: 1 })
  })

  test('a month with nothing closed has no total, not a total of 0', () => {
    const cal = pnlCalendar([{ exited_at: null, gross_pnl: null, net_pnl: null }], '2027-02')
    expect(cal.total).toBeNull()
    expect(cal.net).toBeNull()
    expect(cal.trades).toBe(0)
    expect(cal.weeks).toHaveLength(4) // February 2027 starts on a Monday
  })
})

test.describe('the section', () => {
  test('trades written down by hand are under Trades, and still carry the Screener\'s notice', () => {
    expect(screenerViewFor('/trades/mine')?.id).toBe('journal')
    expect(SCREENER_VIEWS.map((v) => v.id)).toEqual(['board', 'overview', 'stock', 'method', 'journal'])
  })

  test('a channel saved for the first time does not get Screener alerts until they are ticked', () => {
    expect(ALERT_LEVELS).toContain('scanner')
    expect(DEFAULT_ALERT_LEVELS).toEqual(['kill-switch', 'sign-off', 'go-live', 'daily', 'engine', 'plan', 'trade', 'approval', 'report'])
  })
})
