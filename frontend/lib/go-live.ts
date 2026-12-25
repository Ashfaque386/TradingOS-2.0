import type { GoLiveState } from './api'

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
  if (s.sign_off?.status === 'pending') return s.second_person ? 'Its record is good enough; a second person has still to approve it.' : 'Its record is good enough; the sign-off has still to be approved.'
  if (s.sign_off?.problem) return `Its record is good enough, but ${s.sign_off.problem.replace(/\.?$/, '.')}`
  return 'Its record is good enough; the sign-off has not been asked for yet.'
}
