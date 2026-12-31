import type { GoLiveState, ReadinessCheck } from './api'
import type { SettingsPage } from './settings-view'

// The go-live gate's checks in words (backend/src/engine/risk/go_live_gate.py's thresholds).

const TRADES = 30
const DAYS = 21
const DRY_RUNS = 10
const WITHIN = 20

function pct(x: number | null): string {
  return x === null ? '—' : `${Math.round(x * 100)}%`
}

export interface GoLiveRow {
  label: string
  value: string
  pass: boolean
  /** How far along it is, 0 to 1; null for the one that is not a count. */
  share: number | null
}

export function goLiveRows(s: GoLiveState): GoLiveRow[] {
  const count = (label: string, have: number, need: number, pass: boolean | undefined, note = ''): GoLiveRow => ({
    label, value: `${have} of ${need}${note}`, pass: Boolean(pass), share: Math.min(1, have / need),
  })
  return [
    count('Paper trades on real prices', s.trades, TRADES, s.checks.min_trades, s.excluded_modelled ? ` (${s.excluded_modelled} on modelled prices not counted)` : ''),
    count('Days since the first', s.calendar_days, DAYS, s.checks.min_calendar_days),
    count('Clean dry-run days in a row', s.clean_dry_run_days, DRY_RUNS, s.checks.clean_shadow_streak),
    { label: 'Win rate against research', value: `${pct(s.win_rate)} against ${pct(s.research_win_rate)}, within ${WITHIN} points`, pass: Boolean(s.checks.win_rate_divergence), share: null },
  ]
}

/** Why the desk may not trade real money yet, or that it may. */
export function goLiveAnswer(s: GoLiveState): string {
  if (s.live_allowed) return 'Its record is good enough and the sign-off is approved.'
  const left = goLiveRows(s).filter((row) => !row.pass).length
  if (left === 4) return 'None of the four things it needs is done.'
  if (left > 0) return `${left} of the four things it needs ${left === 1 ? 'is' : 'are'} still missing.`
  if (!s.capital_set) return 'Its record is good enough, but the live starting capital is not set.'
  if (s.sign_off?.status === 'pending') return s.second_person ? 'Its record is good enough; a second person has still to approve it.' : 'Its record is good enough; the sign-off has still to be approved.'
  if (s.sign_off?.problem) return `Its record is good enough, but ${s.sign_off.problem.replace(/\.?$/, '.')}`
  return 'Its record is good enough; the sign-off has not been asked for yet.'
}

export interface OnlyYouItem {
  key: string
  label: string
  detail: string
  /** null: the app cannot tell */
  done: boolean | null
  settings: SettingsPage | null
  linkText: string
}

/** What the person has to do themselves before a live order can work. The app's own checks say how two of them
 * stand; without them (still loading, or a role that may not read them) those are not known either. */
export function onlyYou(checks: ReadinessCheck[] | null): OnlyYouItem[] {
  const ok = (key: string) => checks?.find((c) => c.key === key)?.ok ?? false
  const signedIn = ['zerodha', 'upstox'].filter((b) => ok(`broker_${b}`))
  return [
    {
      key: 'static-ip', done: null, settings: null, linkText: '',
      label: 'Register a fixed internet address with your broker',
      detail: 'Zerodha and Upstox take an app’s orders only from a static IP address registered on your developer page there. Ask your internet provider for one. The app cannot check this.',
    },
    {
      key: 'capital', done: checks && ok('live_starting_capital'), settings: 'trading-desk', linkText: 'Set it in Trading desk',
      label: 'Set the live starting capital',
      detail: 'The money you start live trading with. The live kill switch measures losses against it, so going live is refused without it.',
    },
    {
      key: 'sign-in', done: checks && signedIn.length > 0, settings: 'brokers', linkText: 'Sign in under Brokers',
      label: 'Sign in to your broker before 9:15 AM, each trading day',
      detail: signedIn.length > 0 ? 'Signed in today. A sign-in ends early each morning.' : 'A sign-in ends early each morning, and only you can renew it.',
    },
  ]
}
