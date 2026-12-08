'use client'

import type { ScreenerStatus } from '@/lib/api'
import { type ComponentBar, type ScreenerNotice, STATE_LABEL, feedLabel, formatIstTime, rankChange } from '@/lib/screener-board'
import type { WsStatus } from '@/lib/ws'

/** One line: the state, the session, how old the data is, and whether updates are arriving. */
export function ScreenerStatusLine({
  status,
  asOf,
  checkedAt,
  channel,
}: {
  status: ScreenerStatus
  asOf: string | null
  checkedAt: Date | null
  channel: WsStatus
}) {
  const tone = status.state === 'running' ? 'live' : status.state === 'no_broker' || status.state === 'token_expired' ? 'error' : 'idle'
  return (
    <div className="screener-status" aria-label="Screener status">
      <span className="screener-state" data-tone={tone} data-testid="screener-state">
        {STATE_LABEL[status.state]}
      </span>
      {status.session && <span>Session: {status.session === 'regular' ? 'regular' : status.session}</span>}
      <span>Board as of {asOf ? formatIstTime(asOf) : 'never'}</span>
      {status.universe > 0 && <span>{status.universe} stocks screened</span>}
      {status.state === 'running' && <span data-testid="screener-feed">Prices: {feedLabel(status)}</span>}
      <span>Checked {checkedAt ? formatIstTime(checkedAt.toISOString()) : '—'}</span>
      <span>Live updates: {channel === 'open' ? 'connected' : channel === 'connecting' ? 'connecting' : 'reconnecting (checked every minute)'}</span>
    </div>
  )
}

export function ScreenerNotices({ notices }: { notices: ScreenerNotice[] }) {
  if (notices.length === 0) return null
  return (
    <div className="screener-notices" role="status" aria-label="Screener notices">
      {notices.map((notice) => (
        <div key={notice.id} className="screener-notice" data-tone={notice.tone} data-notice={notice.id}>
          <strong>{notice.title}</strong>
          {notice.body}
        </div>
      ))}
    </div>
  )
}

/** Five small bars, one per score component, with the numbers for a screen reader and a tooltip. */
export function ComponentBars({ bars }: { bars: ComponentBar[] }) {
  const text = bars.map((bar) => bar.text).join('; ')
  return (
    <span className="screener-bars" role="img" aria-label={text} title={text}>
      {bars.map((bar) => (
        <span key={bar.key} className="screener-bar" data-missing={bar.value === null}>
          {bar.value !== null && <span style={{ height: `${Math.max(bar.percent ?? 0, 2)}%` }} />}
        </span>
      ))}
    </span>
  )
}

export function RankChangeText({ rank, previous }: { rank: number; previous: number | null }) {
  const change = rankChange({ rank, previous_rank: previous })
  return (
    <span className={change.kind === 'up' ? 'text-bull' : change.kind === 'down' ? 'text-bear' : 'screener-muted'} title={change.label}>
      <span aria-hidden="true">{change.short}</span>
      <span className="sr-only">{change.label}</span>
    </span>
  )
}
