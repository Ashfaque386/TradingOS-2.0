import type { GoLiveState } from './api'

// The go-live gate's checks in words (backend/src/engine/risk/go_live_gate.py's thresholds).

function pct(x: number | null): string {
  return x === null ? '—' : `${Math.round(x * 100)}%`
}

export function goLiveRows(s: GoLiveState): { label: string; value: string; pass: boolean }[] {
  return [
    { label: 'Paper trades on real prices', value: `${s.trades} of 30${s.excluded_modelled ? ` (${s.excluded_modelled} on modelled prices not counted)` : ''}`, pass: Boolean(s.checks.min_trades) },
    { label: 'Days since the first', value: `${s.calendar_days} of 21`, pass: Boolean(s.checks.min_calendar_days) },
    { label: 'Clean dry-run days in a row', value: `${s.clean_dry_run_days} of 10`, pass: Boolean(s.checks.clean_shadow_streak) },
    { label: 'Win rate against research', value: `${pct(s.win_rate)} against ${pct(s.research_win_rate)}, within 20 points`, pass: Boolean(s.checks.win_rate_divergence) },
  ]
}
