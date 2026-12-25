import { test, expect } from '@playwright/test'
import type { OperatingValue } from '../lib/api'
import { holidayDraftProblem, sessionDraftProblem } from '../lib/holiday-settings'
import { askFirst, choiceLabel, formatValue, inputText, isOnOff, limitsText, needsSecondPerson, parseInput, unitWord, valuesMatching, valuesOn } from '../lib/operating-values'

// The values on the Settings pages, and the dates typed into its NSE calendar: how a value reads, what a
// typed input becomes, and what is refused before asking the server (src/core/operator_settings.py and
// src/data/nse_holiday_store.py hold the same rules).

function entry(over: Partial<OperatingValue> = {}): OperatingValue {
  return {
    key: 'paper_quote_max_exchange_age_seconds',
    page: 'trading-desk',
    heading: 'The trading day',
    advanced: false,
    label: 'Oldest exchange stamp acted on',
    help: '',
    kind: 'number',
    unit: 's',
    minimum: 1,
    maximum: 600,
    choices: [],
    choice_labels: [],
    nullable: false,
    value: 20,
    default: 20,
    overridden: false,
    updated_by: null,
    updated_at: null,
    ...over,
  }
}

const capital = entry({ key: 'live_starting_capital', heading: 'Paper or live', label: 'Live starting capital', unit: '₹', minimum: 1, maximum: 1e12, nullable: true, value: null, default: null })
const rate = entry({ key: 'risk_free_rate', advanced: true, label: 'Risk-free rate', unit: 'fraction', minimum: 0, maximum: 0.2, value: 0.07, default: 0.07 })
const roll = entry({ key: 'paper_options_min_days_to_expiry', advanced: true, kind: 'integer', unit: 'days', minimum: 0, maximum: 30, value: 3, default: 3 })
const mode = entry({ key: 'orchestrator_mode', kind: 'choice', unit: null, minimum: null, maximum: null, choices: ['paper', 'dry_run', 'live'], choice_labels: ['Paper', 'Rehearse', 'Live'], heading: 'Paper or live', label: 'Trade on', value: 'paper', default: 'paper' })
const day = entry({ key: 'orchestrator', kind: 'choice', unit: null, minimum: null, maximum: null, choices: ['on', 'off'], label: 'Run the trading day', value: 'on', default: 'off' })
const most = entry({ key: 'orchestrator_max_trades_per_day', kind: 'integer', unit: 'trades', minimum: 1, maximum: 50, label: 'Most trades a day', value: 30, default: 6 })

test.describe('how a value reads', () => {
  test('in its own unit, with "Not set" for an unset capital', () => {
    expect(formatValue(capital, null)).toBe('Not set')
    expect(formatValue(capital, 500000)).toBe('₹5,00,000')
    expect(formatValue(rate, 0.07)).toBe('7%')
    expect(formatValue(rate, 0.065)).toBe('6.5%')
    expect(formatValue(roll, 3)).toBe('3 days')
    expect(formatValue(mode, 'live')).toBe('Live')
    expect(formatValue(entry({ unit: '%' }), 15)).toBe('15%')
    expect(formatValue(entry({ unit: 'R' }), 1.5)).toBe('1.5R')
    expect(formatValue(most, 1)).toBe('1 trade')
    expect(formatValue(most, 30)).toBe('30 trades')
  })

  test('the limits are said in the units the input is typed in', () => {
    expect(limitsText(rate)).toBe('0 to 20')
    expect(limitsText(roll)).toBe('0 to 30')
    // a ceiling nobody reaches is not said
    expect(limitsText(capital)).toBe('₹1 or more')
    expect(limitsText(entry({ minimum: null, maximum: 5 }))).toBe('Up to 5')
    expect(limitsText(mode)).toBe('')
  })

  test('the unit stands beside the box, and a rupee sign before it instead', () => {
    expect(unitWord(rate)).toBe('%')
    expect(unitWord(most, 1)).toBe('trade')
    expect(unitWord(most, 2)).toBe('trades')
    expect(unitWord(capital)).toBe('')
  })

  test('on and off is a switch; anything else is a row of its choices, in the server’s words', () => {
    expect(isOnOff(day)).toBe(true)
    expect(isOnOff(mode)).toBe(false)
    expect(choiceLabel(mode, 'dry_run')).toBe('Rehearse')
    expect(choiceLabel(day, 'on')).toBe('On')
  })

  test('an edit starts from the value as typed: a rate as a percentage, unset as empty', () => {
    expect(inputText(rate, 0.07)).toBe('7')
    expect(inputText(capital, null)).toBe('')
    expect(inputText(capital, 500000)).toBe('5,00,000')
  })
})

test.describe('what a typed value becomes', () => {
  test('numbers, Indian grouping, a rupee sign, and a percentage back to a fraction', () => {
    expect(parseInput(capital, '5,00,000')).toEqual({ ok: true, value: 500000 })
    expect(parseInput(capital, '₹ 250000')).toEqual({ ok: true, value: 250000 })
    expect(parseInput(rate, '6.5')).toEqual({ ok: true, value: 0.065 })
    expect(parseInput(rate, '7%')).toEqual({ ok: true, value: 0.07 })
    expect(parseInput(roll, ' 5 ')).toEqual({ ok: true, value: 5 })
  })

  test('empty is "not set" only where a value may be unset', () => {
    expect(parseInput(capital, '  ')).toEqual({ ok: true, value: null })
    expect(parseInput(roll, '')).toEqual({ ok: false, message: 'This needs a number.' })
  })

  test('refused in words, as the server would', () => {
    expect(parseInput(roll, '2.5')).toEqual({ ok: false, message: 'Type a whole number.' })
    expect(parseInput(roll, '31')).toEqual({ ok: false, message: 'It must be 0 to 30.' })
    expect(parseInput(rate, '25')).toEqual({ ok: false, message: 'It must be 0 to 20.' })
    expect(parseInput(capital, '0')).toEqual({ ok: false, message: 'It must be ₹1 or more.' })
    expect(parseInput(roll, 'soon')).toEqual({ ok: false, message: 'Type a number.' })
    expect(parseInput(roll, '1e3')).toEqual({ ok: false, message: 'Type a number.' })
  })
})

test('a page shows its own values under their headings, in the server’s order, the rarely changed apart', () => {
  const alert = entry({ key: 'engine_alert_confirm_seconds', page: 'alerts' })
  const shown = valuesOn([day, most, mode, capital, roll, rate, alert], 'trading-desk')
  expect(shown.sections.map((s) => [s.heading, s.values.map((v) => v.key)])).toEqual([
    ['The trading day', ['orchestrator', 'orchestrator_max_trades_per_day']],
    ['Paper or live', ['orchestrator_mode', 'live_starting_capital']],
  ])
  expect(shown.advanced.map((v) => v.key)).toEqual(['paper_options_min_days_to_expiry', 'risk_free_rate'])
})

test('a setting is found by its name, its help or one of its choices', () => {
  const all = [day, most, mode, rate]
  expect(valuesMatching(all, 'trades day').map((v) => v.key)).toEqual(['orchestrator_max_trades_per_day'])
  expect(valuesMatching(all, 'REHEARSE').map((v) => v.key)).toEqual(['orchestrator_mode'])
  expect(valuesMatching(all, 'zebra')).toEqual([])
  expect(valuesMatching(all, '')).toEqual([])
})

test('only the changes that cannot be taken back quietly ask first', () => {
  expect(askFirst(capital, 500000)?.description).toContain('Live equity will be measured from ₹5,00,000.')
  expect(askFirst(capital, null)?.description).toContain('no longer be measured')
  expect(askFirst(mode, 'live')?.confirmLabel).toBe('Trade live')
  expect(askFirst(day, 'off')?.description).toContain('nothing closes an open trade')
  expect(askFirst(entry({ key: 'orchestrator_live_autonomy' }), 'on')?.title).toBe('Send live trades without asking')
  const second = entry({ key: 'second_person' })
  expect(askFirst(second, 'off')?.description).toContain('with nobody else checking')
  expect(askFirst(second, 'on')).toBeNull()
  for (const [one, value] of [[mode, 'paper'], [mode, 'dry_run'], [day, 'on'], [most, 12]] as const) expect(askFirst(one, value), one.key).toBeNull()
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

test('a second person is asked unless that was turned off, and while it is not known', () => {
  expect(needsSecondPerson([{ key: 'second_person', value: 'on' }])).toBe(true)
  expect(needsSecondPerson([{ key: 'second_person', value: 'off' }])).toBe(false)
  for (const unknown of [null, undefined, [], [{ key: 'orchestrator', value: 'off' }]]) expect(needsSecondPerson(unknown)).toBe(true)
})
