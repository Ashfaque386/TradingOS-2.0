import { test, expect } from '@playwright/test'
import type { OperatingValue } from '../lib/api'
import { holidayDraftProblem, sessionDraftProblem } from '../lib/holiday-settings'
import { formatValue, groupValues, inputText, limitsText, parseInput, staleAfterSeconds } from '../lib/operating-values'
import { STALE_PRICE_SECONDS, attentionItems } from '../lib/paper-trading'

// Settings > Operating values and NSE holidays: how a value reads, what a typed input becomes, and
// what the form refuses before asking the server (src/core/operator_settings.py,
// src/data/nse_holiday_store.py hold the same rules).

function entry(over: Partial<OperatingValue> = {}): OperatingValue {
  return {
    key: 'paper_tick_max_age_seconds',
    group: 'paper',
    group_label: 'Paper trading',
    label: 'Oldest tick acted on',
    help: '',
    kind: 'number',
    unit: 's',
    minimum: 1,
    maximum: 600,
    choices: [],
    nullable: false,
    value: 20,
    default: 20,
    overridden: false,
    updated_by: null,
    updated_at: null,
    ...over,
  }
}

const capital = entry({ key: 'live_starting_capital', group: 'live', group_label: 'Live account', label: 'Live starting capital', unit: '₹', minimum: 1, maximum: 1e12, nullable: true, value: null, default: null })
const rate = entry({ key: 'risk_free_rate', group: 'engine', group_label: 'Engine', label: 'Risk-free rate', unit: 'fraction', minimum: 0, maximum: 0.2, value: 0.07, default: 0.07 })
const roll = entry({ key: 'paper_futures_roll_days', kind: 'integer', unit: 'days', minimum: 0, maximum: 30, value: 3, default: 3 })
const product = entry({ key: 'paper_trading_product', kind: 'choice', unit: null, minimum: null, maximum: null, choices: ['cnc', 'mis'], value: 'cnc', default: 'cnc' })

test.describe('how a value reads', () => {
  test('in its own unit, with "Not set" for an unset capital', () => {
    expect(formatValue(capital, null)).toBe('Not set')
    expect(formatValue(capital, 500000)).toBe('₹5,00,000')
    expect(formatValue(rate, 0.07)).toBe('7%')
    expect(formatValue(rate, 0.065)).toBe('6.5%')
    expect(formatValue(roll, 3)).toBe('3 days')
    expect(formatValue(product, 'mis')).toBe('Intraday (MIS)')
    expect(formatValue(entry({ unit: '%' }), 15)).toBe('15%')
    expect(formatValue(entry({ key: 'paper_quote_max_exchange_age_seconds', minimum: 0 }), 0)).toBe('0 s (off)')
  })

  test('the limits are said in the units the input is typed in', () => {
    expect(limitsText(rate)).toBe('0 to 20%')
    expect(limitsText(roll)).toBe('0 to 30 days')
    expect(limitsText(capital)).toBe('₹1 to ₹10,00,00,00,00,000')
    expect(limitsText(product)).toBe('Delivery (CNC) or Intraday (MIS)')
    expect(limitsText(entry({ kind: 'choice', unit: null, minimum: null, maximum: null, choices: ['on', 'off'] }))).toBe('On or Off')
  })

  test('an edit starts from the value as typed: a rate as a percentage, unset as empty', () => {
    expect(inputText(rate, 0.07)).toBe('7')
    expect(inputText(capital, null)).toBe('')
    expect(inputText(product, 'cnc')).toBe('cnc')
  })
})

test.describe('what a typed value becomes', () => {
  test('numbers, Indian grouping, a rupee sign, and a percentage back to a fraction', () => {
    expect(parseInput(capital, '5,00,000')).toEqual({ ok: true, value: 500000 })
    expect(parseInput(capital, '₹ 250000')).toEqual({ ok: true, value: 250000 })
    expect(parseInput(rate, '6.5')).toEqual({ ok: true, value: 0.065 })
    expect(parseInput(rate, '7%')).toEqual({ ok: true, value: 0.07 })
    expect(parseInput(roll, ' 5 ')).toEqual({ ok: true, value: 5 })
    expect(parseInput(product, 'mis')).toEqual({ ok: true, value: 'mis' })
  })

  test('empty is "not set" only where a value may be unset', () => {
    expect(parseInput(capital, '  ')).toEqual({ ok: true, value: null })
    expect(parseInput(roll, '')).toEqual({ ok: false, message: 'Oldest tick acted on needs a value.' })
  })

  test('refused in words, as the server would', () => {
    expect(parseInput(roll, '2.5')).toEqual({ ok: false, message: 'Type a whole number.' })
    expect(parseInput(roll, '31')).toEqual({ ok: false, message: 'Must be 0 to 30 days.' })
    expect(parseInput(rate, '25')).toEqual({ ok: false, message: 'Must be 0 to 20%.' })
    expect(parseInput(capital, '0')).toEqual({ ok: false, message: 'Must be ₹1 to ₹10,00,00,00,00,000.' })
    expect(parseInput(roll, 'soon')).toEqual({ ok: false, message: 'Type a number.' })
    expect(parseInput(roll, '1e3')).toEqual({ ok: false, message: 'Type a number.' })
    expect(parseInput(product, 'nrml')).toEqual({ ok: false, message: 'Choose Delivery (CNC) or Intraday (MIS).' })
  })
})

test('values are grouped in the order the server lists them', () => {
  const groups = groupValues([capital, product, roll, rate])
  expect(groups.map((g) => [g.label, g.values.map((v) => v.key)])).toEqual([
    ['Live account', ['live_starting_capital']],
    ['Paper trading', ['paper_trading_product', 'paper_futures_roll_days']],
    ['Engine', ['risk_free_rate']],
  ])
})

test.describe('the Paper Desk follows the stale-price limit in force', () => {
  test('the shipped default until the values load, then the saved one', () => {
    expect(staleAfterSeconds(null)).toBe(STALE_PRICE_SECONDS)
    expect(staleAfterSeconds([entry({ key: 'paper_stale_price_seconds', value: 45 })])).toBe(45)
  })

  test('a lowered limit flags a price as stale sooner', () => {
    const sub = {
      id: 's1', symbol: 'INFY', instrument_kind: 'equity', is_active: true, state: 'active', state_reason: null, managed: true,
      open_legs: 0, unrealized_pnl: 0, quote_refusal: null, last_tick: { price: 100, age_seconds: 60, source: 'zerodha' },
    } as unknown as Parameters<typeof attentionItems>[0][number]
    expect(attentionItems([sub], true)).toEqual([])
    expect(attentionItems([sub], true, 45).map((i) => i.id)).toEqual(['s1:stale'])
  })
})

test.describe('a holiday typed into Settings', () => {
  test('needs a date in the calendar\'s years and a name', () => {
    expect(holidayDraftProblem('', 'Holi')).toBe('Pick the date.')
    expect(holidayDraftProblem('2041-03-22', 'Holi')).toBe('The calendar covers 2020 to 2040.')
    expect(holidayDraftProblem('2027-03-22', '   ')).toBe('Give the holiday its name, as NSE’s circular has it.')
    expect(holidayDraftProblem('2027-03-22', 'x'.repeat(81))).toBe('At most 80 characters.')
    expect(holidayDraftProblem('2027-03-22', ' Holi ')).toBeNull()
  })

  test('a special session needs a date in range, both times, an end after its start, and a name', () => {
    expect(sessionDraftProblem('', '18:15', '19:15', 'Muhurat trading')).toBe('Pick the date.')
    expect(sessionDraftProblem('2041-11-01', '18:15', '19:15', 'Muhurat trading')).toBe('The calendar covers 2020 to 2040.')
    expect(sessionDraftProblem('2027-06-19', '', '19:15', 'Muhurat trading')).toBe('Give the times it opens and closes.')
    expect(sessionDraftProblem('2027-06-19', '18:15', '24:00', 'Muhurat trading')).toBe('Give the times it opens and closes.')
    expect(sessionDraftProblem('2027-06-19', '19:15', '19:15', 'Muhurat trading')).toBe('A session must end after it starts.')
    expect(sessionDraftProblem('2027-06-19', '19:15', '18:15', 'Muhurat trading')).toBe('A session must end after it starts.')
    expect(sessionDraftProblem('2027-06-19', '18:15', '19:15', '  ')).toBe('Give the session its name, as NSE’s circular has it.')
    expect(sessionDraftProblem('2027-06-19', '18:15', '19:15', 'x'.repeat(81))).toBe('At most 80 characters.')
    // Whether the day is a trading day, and overlaps with other sessions, are the server's to say.
    expect(sessionDraftProblem('2027-06-15', '09:30', '10:00', 'DR session')).toBeNull()
  })
})
