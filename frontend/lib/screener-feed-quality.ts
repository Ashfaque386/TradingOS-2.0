// Feed quality on the Method page (Screener gaps plan, g7): each kept session's `bar_check`, how the
// bars built during the session compared with the official candles that replaced them after the close
// (docs/screener/screener-method.md section 1), in words, and the same measures summed per feed, so a streamed
// session can be compared with a polled one. Nothing here is estimated: a session with nothing to
// compare says why.

import type { ScreenerBarCheck, ScreenerFeedCheck } from './api'
import { formatDay } from './screener-board'

export type FeedKind = 'polling' | 'streaming' | 'mixed' | 'none'

export const FEED_NAME: Record<FeedKind, string> = {
  polling: 'Quotes every 5 s',
  streaming: 'Live stream (Zerodha)',
  mixed: 'Both (the stream and quotes)',
  none: 'No samples',
}

/** The feed that built a session's bars: one alone, both, or neither. */
export function feedKind(check: ScreenerBarCheck): FeedKind {
  const polling = check.samples.polling ?? 0
  const streaming = check.samples.streaming ?? 0
  if (polling > 0 && streaming > 0) return 'mixed'
  if (streaming > 0) return 'streaming'
  if (polling > 0) return 'polling'
  return 'none'
}

/** "60%" from a 0..1 share; a dash for none. */
export function formatShare(share: number | null | undefined): string {
  return typeof share === 'number' && Number.isFinite(share) ? `${Math.round(share * 100)}%` : '—'
}

/** "0.025%" from a gap already in percent of the price; a dash for none. */
export function formatGap(pct: number | null | undefined): string {
  return typeof pct === 'number' && Number.isFinite(pct) ? `${pct.toFixed(3)}%` : '—'
}

export type FeedCheckRow = {
  day: string
  label: string
  feed: string
  samples: string
  minutes: number
  highExact: string
  lowExact: string
  meanGap: string
  maxGap: string
  /** Why there is nothing to compare, when there is not. */
  note: string | null
}

function samplesText(check: ScreenerBarCheck): string {
  const parts = Object.entries(check.samples)
    .filter(([, n]) => n > 0)
    .map(([feed, n]) => `${n.toLocaleString('en-IN')} ${feed === 'streaming' ? 'ticks' : 'quotes'}`)
  return parts.length ? parts.join(', ') : 'none'
}

export function feedCheckRow(session: ScreenerFeedCheck): FeedCheckRow {
  const base = { day: session.day, label: formatDay(session.day), minutes: 0 }
  const blank = { highExact: '—', lowExact: '—', meanGap: '—', maxGap: '—' }
  const check = session.bar_check
  if (!check) {
    return {
      ...base,
      ...blank,
      feed: '—',
      samples: '—',
      note: session.backfilled
        ? 'Downloaded from the official candles: there were no in-session bars to compare.'
        : 'Kept before this check existed.',
    }
  }
  const kind = feedKind(check)
  if (check.minutes === 0) {
    return {
      ...base,
      ...blank,
      feed: FEED_NAME[kind],
      samples: samplesText(check),
      note: session.recovered
        ? 'Rebuilt from the official candles after a restart: no in-session bars to compare.'
        : 'No minute was both sampled and in the official candles.',
    }
  }
  return {
    ...base,
    feed: FEED_NAME[kind],
    samples: samplesText(check),
    minutes: check.minutes,
    highExact: formatShare(check.high_exact_share),
    lowExact: formatShare(check.low_exact_share),
    meanGap: `${formatGap(check.high_gap_pct_mean)} / ${formatGap(check.low_gap_pct_mean)}`,
    maxGap: `${formatGap(check.high_gap_pct_max)} / ${formatGap(check.low_gap_pct_max)}`,
    note: null,
  }
}

export type FeedSummary = {
  kind: FeedKind
  feed: string
  sessions: number
  minutes: number
  highExact: string
  lowExact: string
  meanGap: string
}

/** Per feed, over the sessions with minutes compared: the exact shares and mean gaps weighted by
 * minutes (a short session counts for less), in the order polling, streaming, mixed. */
export function feedSummaries(sessions: ScreenerFeedCheck[]): FeedSummary[] {
  type Sum = { sessions: number; minutes: number; high: number; low: number; highGap: number; lowGap: number }
  const sums = new Map<FeedKind, Sum>()
  for (const session of sessions) {
    const check = session.bar_check
    if (!check || check.minutes === 0) continue
    const kind = feedKind(check)
    if (kind === 'none') continue
    const sum = sums.get(kind) ?? { sessions: 0, minutes: 0, high: 0, low: 0, highGap: 0, lowGap: 0 }
    const n = check.minutes
    sum.sessions += 1
    sum.minutes += n
    sum.high += (check.high_exact_share ?? 0) * n
    sum.low += (check.low_exact_share ?? 0) * n
    sum.highGap += (check.high_gap_pct_mean ?? 0) * n
    sum.lowGap += (check.low_gap_pct_mean ?? 0) * n
    sums.set(kind, sum)
  }
  const order: FeedKind[] = ['polling', 'streaming', 'mixed']
  return order
    .filter((kind) => sums.has(kind))
    .map((kind) => {
      const sum = sums.get(kind)!
      return {
        kind,
        feed: FEED_NAME[kind],
        sessions: sum.sessions,
        minutes: sum.minutes,
        highExact: formatShare(sum.high / sum.minutes),
        lowExact: formatShare(sum.low / sum.minutes),
        meanGap: `${formatGap(sum.highGap / sum.minutes)} / ${formatGap(sum.lowGap / sum.minutes)}`,
      }
    })
}
