import { expect, test } from '@playwright/test'
import type { GoLiveState } from '../lib/api'
import { goLiveRows } from '../lib/go-live'

// The go-live gate's checks in words (lib/go-live.ts).

const state: GoLiveState = {
  eligible: false, checks: { min_trades: true, min_calendar_days: false, clean_shadow_streak: false, win_rate_divergence: true },
  reasons: [], trades: 31, calendar_days: 12, clean_dry_run_days: 3, win_rate: 0.45, research_win_rate: 0.5,
  excluded_modelled: 4, first_trade_day: '2026-12-03', dry_run_days: 3, dry_run_failed_days: 0, notes: [],
  sign_off: null, live_allowed: false,
}

test('each check says where it stands and against what', () => {
  const rows = goLiveRows(state)
  expect(rows.map((r) => [r.label, r.value, r.pass])).toEqual([
    ['Paper trades on real prices', '31 of 30 (4 on modelled prices not counted)', true],
    ['Days since the first', '12 of 21', false],
    ['Clean dry-run days in a row', '3 of 10', false],
    ['Win rate against research', '45% against 50%, within 20 points', true],
  ])
  expect(goLiveRows({ ...state, excluded_modelled: 0, win_rate: null })[0].value).toBe('31 of 30')
  expect(goLiveRows({ ...state, win_rate: null, research_win_rate: null })[3].value).toBe('— against —, within 20 points')
})
