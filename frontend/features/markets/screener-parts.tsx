'use client'

import type { ScreenerStatus } from '@/lib/api'
import { type ComponentBar, type ScreenerNotice, STATE_LABEL, feedLabel, formatIstTime, rankChange } from '@/lib/screener-board'
import { cn } from '@/lib/utils'
import type { WsStatus } from '@/lib/ws'

const STATE_TAG: Record<string, string> = { running: 'tag-up', no_broker: 'tag-down', token_expired: 'tag-down' }

/**
 * Where the Screener stands, said once: its state, how old the figures are, and anything a person has to
 * know to read them. That updates are arriving is not worth a word; that they are not, is.
 */
export function ScreenerNow({
  status,
  asOf,
  channel,
  notices,
}: {
  status: ScreenerStatus
  asOf: string | null
  channel: WsStatus
  notices: ScreenerNotice[]
}) {
  const running = status.state === 'running'
  // A closed market is the tag, and the notice of an old board says the rest of it. Any other state also
  // says what to do about it, so it stays.
  const dated = notices.some((n) => n.id === 'final' || n.id === 'not-live')
  const shown = notices.filter((n) => !(dated && n.id === 'state-closed'))
  return (
    <section className="market-now" aria-label="Screener status">
      <p className="market-now-line">
        <span className={cn('tag', STATE_TAG[status.state])} data-testid="screener-state">{STATE_LABEL[status.state]}</span>
        <span>{asOf ? `Figures of ${formatIstTime(asOf)}` : 'No figures yet'}</span>
        {status.universe > 0 && <span>{status.universe} stocks</span>}
        {status.session && status.session !== 'regular' && <span>{status.session} session</span>}
        {running && <span data-testid="screener-feed">Prices: {feedLabel(status)}</span>}
        {running && channel !== 'open' && <span className="warn">Live updates are reconnecting; checked every minute until then</span>}
      </p>
      {shown.length > 0 && (
        <div className="market-notices" role="status" aria-label="Screener notices">
          {shown.map((notice) => (
            <p key={notice.id} data-tone={notice.tone} data-notice={notice.id}>
              {/* The state's own title is the tag above. */}
              {!notice.id.startsWith('state-') && <strong>{notice.title}. </strong>}
              {notice.body}
            </p>
          ))}
        </div>
      )}
    </section>
  )
}

/** Five small bars, one per part of the score, with the numbers for a screen reader and a tooltip. */
export function ComponentBars({ bars }: { bars: ComponentBar[] }) {
  const text = bars.map((bar) => bar.text).join('; ')
  return (
    <span className="drivers" role="img" aria-label={text} title={text}>
      {bars.map((bar) => (
        <span key={bar.key} data-missing={bar.value === null}>
          {bar.value !== null && <i style={{ height: `${Math.max(bar.percent ?? 0, 4)}%` }} />}
        </span>
      ))}
    </span>
  )
}

export function RankChangeText({ rank, previous }: { rank: number; previous: number | null }) {
  const change = rankChange({ rank, previous_rank: previous })
  return (
    <span className={change.kind === 'up' ? 'up' : change.kind === 'down' ? 'down' : 'quiet'} title={change.label}>
      <span aria-hidden="true">{change.short}</span>
      <span className="sr-only">{change.label}</span>
    </span>
  )
}
