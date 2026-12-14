import { expect, test } from '@playwright/test'
import type { PlaybookBacktest } from '../lib/api'
import { curvePoints, settingsWords, verdict } from '../lib/playbook-backtests'
import { PLAYBOOK_RULES, valueWords } from '../lib/playbooks'

// One pipeline, stage C: a playbook backtest in words, and the playbooks' settings in words.

function bt(over: Partial<PlaybookBacktest> = {}): PlaybookBacktest {
  return {
    id: 'b', status: 'done', requested_by: 'pm', started_at: '', finished_at: '', first_day: '2026-11-03',
    last_day: '2026-12-01', days: 20, params: { first_day: '2026-11-03', last_day: '2026-12-01', settings: {} },
    results: { score: { trades: 12, won: 5, net: -1234.4, avg_r: -0.21, by_playbook: {} }, curve: [{ day: '2026-11-03', symbol: 'A', total: 50 }] },
    error: null, ...over,
  }
}

test('a backtest says what it found, ran or why it failed', () => {
  expect(verdict(bt())).toBe('12 trades over 20 days, 5 won, −₹1,234 after costs, -0.21R a trade.')
  expect(verdict(bt({ status: 'running' }))).toBe('Running: about a minute a day.')
  expect(verdict(bt({ status: 'failed', error: 'no recorded day' }))).toBe('Failed: no recorded day')
  expect(verdict(bt({ days: 1, results: { score: { trades: 0, won: 0, net: 0, avg_r: null, by_playbook: {} } } }))).toBe('No trade over 1 day.')
  expect(curvePoints(bt())).toEqual([{ at: '2026-11-03T00:00:00', symbol: 'A', equity: 50 }])
})

test('the settings a backtest changed are said in words', () => {
  expect(settingsWords(bt())).toBe('the current settings')
  expect(settingsWords(bt({ params: { settings: { target_r: 1.5, instrument: 'futures' } } }))).toBe('target 1.5, traded with futures')
})

test('the three playbooks, and their settings in words', () => {
  expect(PLAYBOOK_RULES.map((p) => p.id)).toEqual(['orb', 'ob_retest', 'sweep_reversal'])
  expect(valueWords(2500, '₹')).toBe('₹2,500')
  expect(valueWords(10, '%')).toBe('10%')
  expect(valueWords(2, null)).toBe('2')
  expect(valueWords('dry_run', null)).toBe('dry run')
  expect(valueWords(null, null)).toBe('—')
})
