import { expect, test } from '@playwright/test'
import type { GoLiveState } from '../lib/api'
import { goLiveAnswer, goLiveRows, onlyYou } from '../lib/go-live'

// The go-live gate's checks in words (lib/go-live.ts).

const state: GoLiveState = {
  eligible: false, checks: { min_trades: true, min_calendar_days: false, clean_shadow_streak: false, win_rate_divergence: true },
  reasons: [], trades: 31, calendar_days: 12, clean_dry_run_days: 3, win_rate: 0.45, research_win_rate: 0.5,
  excluded_modelled: 4, first_trade_day: '2026-12-03', dry_run_days: 3, dry_run_failed_days: 0, notes: [],
  sign_off: null, live_allowed: false, capital_set: true, second_person: true,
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

test('how far along each check is, the one that is not a count left out', () => {
  expect(goLiveRows(state).map((r) => r.share)).toEqual([1, 12 / 21, 0.3, null])
})

test('the page opens with the answer: what is missing, who has to agree, or that it may', () => {
  expect(goLiveAnswer(state)).toBe('2 of the four things it needs are still missing.')
  expect(goLiveAnswer({ ...state, checks: { ...state.checks, min_calendar_days: true } })).toBe('1 of the four things it needs is still missing.')
  expect(goLiveAnswer({ ...state, checks: {} })).toBe('None of the four things it needs is done.')
  const ready = { ...state, eligible: true, checks: { min_trades: true, min_calendar_days: true, clean_shadow_streak: true, win_rate_divergence: true } }
  const signOff = (over: object) => ({ ...ready, sign_off: { status: 'pending', problem: null, ...over } }) as unknown as GoLiveState
  expect(goLiveAnswer(ready)).toBe('Its record is good enough; the sign-off has not been asked for yet.')
  expect(goLiveAnswer(signOff({}))).toBe('Its record is good enough; a second person has still to approve it.')
  // an operator who runs the app alone approves it themselves
  expect(goLiveAnswer({ ...signOff({}), second_person: false })).toBe('Its record is good enough; the sign-off has still to be approved.')
  expect(goLiveAnswer(signOff({ status: 'approved', problem: 'the sign-off is 31 days old' }))).toBe('Its record is good enough, but the sign-off is 31 days old.')
  expect(goLiveAnswer({ ...ready, live_allowed: true })).toBe('Its record is good enough and the sign-off is approved.')
  expect(goLiveAnswer({ ...signOff({ status: 'approved' }), capital_set: false })).toBe('Its record is good enough, but the live starting capital is not set.')
  // a request that is waiting does not make a poor record good
  expect(goLiveAnswer({ ...signOff({}), checks: state.checks })).toBe('2 of the four things it needs are still missing.')
})

test('what only the person can do: two are read from the checks, the broker’s side is not known', () => {
  const check = (key: string, ok: boolean) => ({ key, ok, label: key, detail: '', where: '' })
  const done = (checks: Parameters<typeof onlyYou>[0]) => onlyYou(checks).map((i) => i.done)
  expect(onlyYou(null).map((i) => i.key)).toEqual(['static-ip', 'capital', 'sign-in'])
  expect(done(null)).toEqual([null, null, null])
  expect(done([])).toEqual([null, false, false])
  expect(done([check('live_starting_capital', true), check('broker_zerodha', false), check('broker_upstox', false)])).toEqual([null, true, false])
  // one broker is enough
  expect(done([check('live_starting_capital', false), check('broker_zerodha', false), check('broker_upstox', true)])).toEqual([null, false, true])
})
