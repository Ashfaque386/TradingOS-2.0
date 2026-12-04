// The words for gap G17's two checks (components/analysis/broker-check-tab.tsx). Pure: tested directly
// in e2e/broker-check-logic.spec.ts.

import type { BrokerComparison, BrokerRecordings } from './api'

/** What is still to be recorded, or that both are in. */
export function recordingsSummary(r: BrokerRecordings): string {
  if (r.still_needed.length === 0) return 'Both recordings are in: one with the market open, one after the close.'
  const what = r.still_needed.map((s) => (s === 'open' ? 'one with the market open (about 10:30 IST)' : 'one after the close (about 15:50 IST)'))
  return `Still to record: ${what.join(' and ')}. The app records it on the next trading day Upstox is connected.`
}

/** One sentence on what the comparison found. */
export function comparisonSummary(c: BrokerComparison): string {
  if (c.days_compared === 0) return `Neither broker returned a day both have for ${c.symbol} between ${c.start} and ${c.end}.`
  if (c.days_differing === 0) return `Zerodha and Upstox agree on ${c.symbol} on all ${c.days_compared} days compared.`
  const steps =
    c.steps.length === 0
      ? 'The difference never steps, so it is not an adjustment for a corporate action.'
      : `The ratio steps on ${c.steps.map((s) => s.day).join(', ')}: an adjustment one broker made and the other did not, or made differently.`
  return `${c.days_differing} of ${c.days_compared} days differ, by up to ${c.max_difference_pct?.toFixed(2)}%. ${steps}`
}
