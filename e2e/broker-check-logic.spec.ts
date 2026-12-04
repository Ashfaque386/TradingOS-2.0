import { expect, test } from '@playwright/test'
import type { BrokerComparison } from '../lib/api'
import { comparisonSummary, recordingsSummary } from '../lib/broker-check'

// Gap G17's two checks, as the Analysis page words them. No browser, no backend.

const comparison = (over: Partial<BrokerComparison> = {}): BrokerComparison => ({
  symbol: 'INFY', start: '2025-11-01', end: '2026-12-03', days_compared: 270, days_differing: 0, max_difference_pct: 0,
  only_zerodha: 0, only_upstox: 0, steps: [], largest: [], ...over,
})

test('the recordings say what is still to come', () => {
  expect(recordingsSummary({ recordings: [], still_needed: ['open', 'closed'] })).toBe(
    'Still to record: one with the market open (about 10:30 IST) and one after the close (about 15:50 IST). The app records it on the next trading day Upstox is connected.',
  )
  expect(recordingsSummary({ recordings: [], still_needed: [] })).toBe('Both recordings are in: one with the market open, one after the close.')
})

test('the comparison says whether the brokers agree, and where an adjustment differs', () => {
  expect(comparisonSummary(comparison())).toBe('Zerodha and Upstox agree on INFY on all 270 days compared.')
  expect(comparisonSummary(comparison({ days_differing: 160, max_difference_pct: 2.04, steps: [{ day: '2026-05-30', ratio_before: 0.98, ratio_after: 1 }] }))).toBe(
    '160 of 270 days differ, by up to 2.04%. The ratio steps on 2026-05-30: an adjustment one broker made and the other did not, or made differently.',
  )
  expect(comparisonSummary(comparison({ days_differing: 3, max_difference_pct: 0.5 }))).toContain('never steps')
  expect(comparisonSummary(comparison({ days_compared: 0 }))).toContain('Neither broker returned')
})
