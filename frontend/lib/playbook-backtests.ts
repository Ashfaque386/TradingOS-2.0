import type { PlaybookBacktest } from './api'
import { many, profit, results } from './format'

// Backtests of the playbooks (lib/api/research.ts PlaybookBacktest): their words and their curve.

export const PLAYBOOK_IDS = ['orb', 'ob_retest', 'sweep_reversal'] as const

export function curvePoints(bt: PlaybookBacktest): { at: string; symbol: string; equity: number }[] {
  return (bt.results.curve ?? []).map((c) => ({ at: c.day, symbol: c.symbol, equity: c.total }))
}

export function verdict(bt: PlaybookBacktest): string {
  if (bt.status === 'running') return 'Running: about a minute a day.'
  if (bt.status === 'failed') return `Failed: ${bt.error ?? 'no reason given'}`
  const s = bt.results.score
  if (!s || s.trades === 0) return `No trade over ${many(bt.days, 'day')}.`
  const avg = s.avg_r === null ? '' : `, ${results(s.avg_r)} a trade`
  return `${many(s.trades, 'trade')} over ${many(bt.days, 'day')}, ${s.won} won, ${profit(s.net)} after costs${avg}.`
}

/** The settings a backtest changed, in words; "the current settings" when none. */
export function settingsWords(bt: PlaybookBacktest): string {
  const s = bt.params.settings ?? {}
  const keys = Object.keys(s)
  if (keys.length === 0) return 'the current settings'
  const words: Record<string, string> = { target_r: 'target', stop_buffer_atr: 'stop buffer', min_edge: 'minimum edge', instrument: 'traded with', max_loss_per_trade: 'most a trade may lose', capital: 'capital' }
  return keys.map((k) => `${words[k] ?? k} ${s[k]}`).join(', ')
}
