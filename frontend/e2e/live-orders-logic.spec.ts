import { expect, test } from '@playwright/test'
import type { LiveOrder } from '../lib/api'
import { countdown, normalisedWords, ordered, outcome, secondsLeft, whatFor, wordsMatch } from '../lib/live-orders'

// Live mode's orders (lib/live-orders.ts): the approving words are compared as the server compares
// them, and each ticket's state is said in words.

function order(over: Partial<LiveOrder> = {}): LiveOrder {
  return {
    id: 'a', day: '2026-12-15', kind: 'entry', trade_id: null, symbol: 'SBIN', side: 'buy', quantity: 44,
    product: 'MIS', phrase: 'BUY 44 SBIN K7Q2', status: 'waiting', autonomous: false, words: 'Buy 44 SBIN at market.',
    plan: {}, created_at: '2026-12-15T04:30:00Z', expires_at: '2026-12-15T04:32:00Z', decided_by: null,
    decided_at: null, broker_name: null, broker_order_id: null, quote_price: null, fill_price: null, filled_quantity: null, reason: null,
    ...over,
  }
}

test('the words match only when they are the order’s own', () => {
  expect(normalisedWords('  buy 44   sbin k7q2 ')).toBe('BUY 44 SBIN K7Q2')
  expect(wordsMatch('“buy 44 sbin K7Q2”', 'BUY 44 SBIN K7Q2')).toBe(true)
  expect(wordsMatch('yes', 'BUY 44 SBIN K7Q2')).toBe(false)
  expect(wordsMatch('BUY 45 SBIN K7Q2', 'BUY 44 SBIN K7Q2')).toBe(false)
  expect(wordsMatch('', '')).toBe(false)
})

test('the countdown runs to zero and stays there', () => {
  const start = Date.parse('2026-12-15T04:30:00Z')
  expect(secondsLeft(order(), start)).toBe(120)
  expect(secondsLeft(order(), start + 119_500)).toBe(0)
  expect(secondsLeft(order(), start + 600_000)).toBe(0)
  expect(secondsLeft(order({ expires_at: null }), start)).toBeNull()
  expect(countdown(102)).toBe('1:42')
  expect(countdown(5)).toBe('0:05')
})

test('each outcome is said, and waiting tickets come first', () => {
  expect(outcome(order({ status: 'filled', fill_price: 1120.4 }))).toBe('Filled at ₹1,120.40')
  expect(outcome(order({ status: 'submitted', broker_name: 'zerodha' }))).toBe('At the broker (zerodha)')
  expect(outcome(order({ status: 'failed', reason: 'no broker is connected' }))).toBe('Not sent: no broker is connected')
  expect(outcome(order({ status: 'declined', decided_by: 'risk@x' }))).toBe('Declined, not sent by risk@x')
  expect(outcome(order({ status: 'expired' }))).toBe('Expired, not sent')
  expect(outcome(order({ status: 'dry_run' }))).toBe('Dry run: every check passed, not sent')
  expect(outcome(order({ status: 'unknown', reason: 'the line dropped' }))).toBe('No answer from the broker yet: the line dropped')
  expect(outcome(order({ status: 'filled', fill_price: 1120.4, filled_quantity: 44 }))).toBe('Filled at ₹1,120.40')
  expect(outcome(order({ status: 'filled', fill_price: 1120.4, filled_quantity: 20 }))).toBe('Filled at ₹1,120.40, 20 of 44')
  const split = ordered([
    order({ id: 'old', status: 'filled', created_at: '2026-12-15T04:00:00Z' }),
    order({ id: 'late', expires_at: '2026-12-15T04:40:00Z' }),
    order({ id: 'soon', expires_at: '2026-12-15T04:31:00Z' }),
    order({ id: 'new', status: 'failed', created_at: '2026-12-15T05:00:00Z' }),
  ])
  expect(split.waiting.map((o) => o.id)).toEqual(['soon', 'late'])
  expect(split.done.map((o) => o.id)).toEqual(['new', 'old'])
})

test('a ticket says whether it opens a trade, closes one, or is the stop resting at the broker', () => {
  expect(whatFor(order())).toBe('Buy 44 SBIN')
  expect(whatFor(order({ kind: 'exit', side: 'sell' }))).toBe('Exit: Sell 44 SBIN')
  expect(whatFor(order({ kind: 'stop', side: 'sell' }))).toBe('Stop: Sell 44 SBIN')
})
