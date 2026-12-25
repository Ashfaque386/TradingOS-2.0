// The orchestrator's playbooks in words (backend/src/orchestrator/playbooks.py): what each looks
// for, where its stop goes, and the steps every one goes through before a trade.

import { rupees } from './format'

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

export const STEPS: { name: string; what: string }[] = [
  { name: 'An exit plan', what: 'The playbook’s stop, a target at the set number of R, and out by 3:10 PM whatever happens.' },
  { name: 'The odds', what: 'The rest of the day is replayed 4,000 times from the stock’s own recent sessions. A trade that leans toward its stop by more than the minimum edge is skipped, and so is one expected to make less than the least expected R after costs, when that is set.' },
  { name: 'The size', what: 'The most a trade may lose, costs included, decides it, and the largest position caps it. A trade whose costs would take too much of its risk is skipped, when that is set.' },
  { name: 'The day’s risk budget', what: 'The loss and the trades of the day so far, the hours new trades are allowed, shorts, NSE’s F&O ban list and results days.' },
  { name: 'The risk gate', what: 'The kill switch first, then compliance, the scan for uncovered options, and how closely the stock follows NIFTY.' },
]

/** One setting's value in words, from the operating values or the risk limits: `₹2,500`, `10%`, `Dry run`. */
export function valueWords(value: unknown, unit: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'number') {
    if (unit === '₹') return rupees(value)
    return `${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}${unit ? ` ${unit}`.replace(' %', '%') : ''}`
  }
  const words = String(value).replaceAll('_', ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}
