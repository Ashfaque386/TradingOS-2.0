import type { PlaybookBacktest } from './api'

// Backtests of the playbooks (lib/api/research.ts PlaybookBacktest): their words and their curve.

export const PLAYBOOK_IDS = ['orb', 'ob_retest', 'sweep_reversal'] as const

export function curvePoints(bt: PlaybookBacktest): { at: string; symbol: string; equity: number }[] {
  return (bt.results.curve ?? []).map((c) => ({ at: `${c.day}T00:00:00`, symbol: c.symbol, equity: c.total }))
}

export function verdict(bt: PlaybookBacktest): string {
  if (bt.status === 'running') return 'Running: about a minute a day.'
  if (bt.status === 'failed') return `Failed: ${bt.error ?? 'no reason given'}`
  const s = bt.results.score
  if (!s || s.trades === 0) return `No trade over ${bt.days} day${bt.days === 1 ? '' : 's'}.`
  const avg = s.avg_r === null ? '' : `, ${s.avg_r >= 0 ? '+' : ''}${s.avg_r.toFixed(2)}R a trade`
  const net = `${s.net >= 0 ? '+' : '−'}₹${Math.abs(s.net).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
  return `${s.trades} trades over ${bt.days} days, ${s.won} won, ${net} after costs${avg}.`
}

/** The settings a backtest changed, in words; "the current settings" when none. */
export function settingsWords(bt: PlaybookBacktest): string {
  const s = bt.params.settings ?? {}
  const keys = Object.keys(s)
  if (keys.length === 0) return 'the current settings'
  const words: Record<string, string> = { target_r: 'target', stop_buffer_atr: 'stop buffer', min_edge: 'minimum edge', instrument: 'traded with', max_loss_per_trade: 'most a trade may lose', capital: 'capital' }
  return keys.map((k) => `${words[k] ?? k} ${s[k]}`).join(', ')
}
