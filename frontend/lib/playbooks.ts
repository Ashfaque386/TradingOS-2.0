// The orchestrator's playbooks in words (backend/src/orchestrator/playbooks.py): what each looks
// for, where its stop goes, and the steps every one goes through before a trade.

export interface PlaybookRules { id: 'orb' | 'ob_retest' | 'sweep_reversal'; name: string; looksFor: string; stop: string }

export const PLAYBOOK_RULES: PlaybookRules[] = [
  {
    id: 'orb',
    name: 'Opening-range breakout',
    looksFor: 'The first 5-minute close beyond the stock’s 15-minute opening range (9:15 to 9:30), above it to buy, below it to sell short. Never a wick: the close must be outside.',
    stop: 'The opening range’s midpoint.',
  },
  {
    id: 'ob_retest',
    name: 'Order-block retest',
    looksFor: 'Price comes back into a fresh order block that formed today, and the minute closes there, in the block’s direction (the Screener’s own blocks).',
    stop: 'Just beyond the block, by the stop buffer (a share of the day’s ATR).',
  },
  {
    id: 'sweep_reversal',
    name: 'Liquidity-sweep reversal',
    looksFor: 'Price pokes through a liquidity level (equal highs or lows, yesterday’s high or low, the opening range) and closes back inside it within the confirmation bars. The trade goes against the poke.',
    stop: 'Just beyond the poke’s extreme.',
  },
]

export const STEPS = [
  'An exit plan: the stop above, a target at the set number of R, out by 3:10 PM.',
  'The odds: the rest of the day replayed 4,000 times from the stock’s own recent sessions; a trade leaning toward its stop beyond the minimum edge is skipped, and, when set, one whose average R after costs is under the least expected R.',
  'The size: the most a trade may lose, costs included, decides it; the largest position caps it. When set, a trade whose round-trip costs take more of its risk than the most costs, in R, is skipped.',
  'The day’s risk budget: the day’s loss and trades, the entry window, shorts, NSE’s F&O ban list and results days.',
  'The risk gate: the kill switch first, compliance, the naked-options scan, and how closely the stock follows NIFTY.',
]

/** One setting's value in words, from the operating values or the risk limits. */
export function valueWords(value: unknown, unit: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'number') {
    if (unit === '₹') return `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
    return `${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}${unit ? ` ${unit}`.replace(' %', '%') : ''}`
  }
  return String(value).replace('_', ' ')
}
