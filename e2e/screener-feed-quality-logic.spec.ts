import { expect, test } from '@playwright/test'
import type { ScreenerBarCheck, ScreenerFeedCheck } from '../lib/api'
import { feedCheckRow, feedKind, feedSummaries, formatGap, formatShare } from '../lib/screener-feed-quality'

// Feed quality on the Method page (Screener gaps plan, g7), with no browser and no backend: each kept
// session's bar_check in words, a session with nothing to compare saying why, and the per-feed summary
// weighted by the minutes compared.

function check(over: Partial<ScreenerBarCheck> = {}): ScreenerBarCheck {
  return {
    samples: { polling: 900, streaming: 0 },
    minutes: 100,
    high_exact_share: 0.6,
    low_exact_share: 0.5,
    high_gap_pct_mean: 0.02,
    low_gap_pct_mean: 0.04,
    high_gap_pct_max: 0.2,
    low_gap_pct_max: 0.3,
    ...over,
  }
}

function session(day: string, bar_check: ScreenerBarCheck | null, over: Partial<ScreenerFeedCheck> = {}): ScreenerFeedCheck {
  return { day, recovered: false, backfilled: false, stocks: 200, bar_check, ...over }
}

test('the feed that built a session: one alone, both, or none', () => {
  expect(feedKind(check())).toBe('polling')
  expect(feedKind(check({ samples: { polling: 0, streaming: 5000 } }))).toBe('streaming')
  expect(feedKind(check({ samples: { polling: 40, streaming: 5000 } }))).toBe('mixed')
  expect(feedKind(check({ samples: {} }))).toBe('none')
})

test('shares and gaps in words, and a dash for nothing', () => {
  expect(formatShare(0.555)).toBe('56%')
  expect(formatShare(null)).toBe('—')
  expect(formatGap(0.0246)).toBe('0.025%')
  expect(formatGap(undefined)).toBe('—')
})

test('a compared session is a row of measures', () => {
  expect(feedCheckRow(session('2026-12-04', check()))).toEqual({
    day: '2026-12-04',
    label: expect.stringContaining('2026'),
    feed: 'Quotes every 5 s',
    samples: '900 quotes',
    minutes: 100,
    highExact: '60%',
    lowExact: '50%',
    meanGap: '0.020% / 0.040%',
    maxGap: '0.200% / 0.300%',
    note: null,
  })
  expect(feedCheckRow(session('2026-12-05', check({ samples: { polling: 12, streaming: 48000 } }))).samples).toBe(
    '12 quotes, 48,000 ticks',
  )
})

test('a session with nothing to compare says why instead of showing numbers', () => {
  const backfilled = feedCheckRow(session('2026-11-20', null, { backfilled: true }))
  expect(backfilled.note).toContain('Downloaded from the official candles')
  expect([backfilled.highExact, backfilled.meanGap]).toEqual(['—', '—'])
  expect(feedCheckRow(session('2026-11-21', null)).note).toBe('Kept before this check existed.')
  const recovered = feedCheckRow(session('2026-11-22', check({ minutes: 0, samples: {} }), { recovered: true }))
  expect(recovered.note).toContain('Rebuilt from the official candles after a restart')
  expect(recovered.feed).toBe('No samples')
  expect(feedCheckRow(session('2026-11-23', check({ minutes: 0 }))).note).toContain('No minute was both sampled')
})

test('the summary per feed weights each session by its minutes and leaves out what was not compared', () => {
  const sessions = [
    session('2026-12-04', check({ minutes: 300, high_exact_share: 0.5, low_exact_share: 0.4, high_gap_pct_mean: 0.03, low_gap_pct_mean: 0.05 })),
    session('2026-12-03', check({ minutes: 100, high_exact_share: 0.9, low_exact_share: 0.8, high_gap_pct_mean: 0.01, low_gap_pct_mean: 0.01 })),
    session('2026-12-02', check({ samples: { polling: 0, streaming: 50000 }, minutes: 370, high_exact_share: 0.95, low_exact_share: 0.94 })),
    session('2026-12-01', null, { backfilled: true }),
    session('2026-11-30', check({ minutes: 0 }), { recovered: true }),
  ]
  expect(feedSummaries(sessions)).toEqual([
    { kind: 'polling', feed: 'Quotes every 5 s', sessions: 2, minutes: 400, highExact: '60%', lowExact: '50%', meanGap: '0.025% / 0.040%' },
    { kind: 'streaming', feed: 'Live stream (Zerodha)', sessions: 1, minutes: 370, highExact: '95%', lowExact: '94%', meanGap: '0.020% / 0.040%' },
  ])
  expect(feedSummaries([])).toEqual([])
})
