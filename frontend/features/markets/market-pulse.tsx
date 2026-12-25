'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Swing } from '@/components/ui/figures'
import { Panel } from '@/components/ui/panel'
import { getMarketPulse } from '@/lib/api'
import { change, momentShort, tone } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

const CALM_BELOW = 15
const NERVOUS_ABOVE = 22
const [LOW, HIGH] = [10, 35]

/**
 * India VIX and how the sector and world indices moved today. The server answers 503 with its reason when
 * it has no source for them: a state, not a failure, so it is one line without "Try again" (which would
 * only get the same answer). It keeps asking, so the figures appear by themselves once there is a source.
 */
export function MarketPulseFigures() {
  const { data: pulse, error, errorStatus, refresh } = usePolling(getMarketPulse, { intervalMs: 30_000 })
  if (!pulse) {
    if (error && errorStatus !== 503) return <ErrorNotice message={`India VIX and the indices could not be loaded: ${error}`} onRetry={() => void refresh()} />
    return <p role="status" className="note">India VIX, sector and world indices: {error ? `not available yet. ${error.charAt(0).toUpperCase()}${error.slice(1).replace(/\.+$/, '')}.` : 'loading…'}</p>
  }
  const vix = pulse.india_vix
  const mood = vix < CALM_BELOW ? 'Calm' : vix <= NERVOUS_ABOVE ? 'Watchful' : 'Nervous'
  const at = (value: number) => `${((Math.min(Math.max(value, LOW), HIGH) - LOW) / (HIGH - LOW)) * 100}%`
  return (
    <div className="cols cols-even cols-loose">
      <Panel title="Sector indices" note="Change today.">
        <Movers moves={pulse.sector_indices_change_pct} />
      </Panel>
      <div className="stack">
        <Panel title="India VIX" note="How big a swing option prices expect over the next month.">
          <p className="vix-now"><b>{vix.toFixed(2)}</b> {mood}</p>
          <div className="vix-scale" aria-hidden="true">
            <i className="up" style={{ width: at(CALM_BELOW) }} />
            <i className="warn" style={{ width: `calc(${at(NERVOUS_ABOVE)} - ${at(CALM_BELOW)})` }} />
            <i className="down" />
            <b style={{ left: at(vix) }} />
          </div>
          <p className="note">Under {CALM_BELOW} is calm, over {NERVOUS_ABOVE} is nervous.</p>
        </Panel>
        <Panel title="World indices" note="Change in their latest session.">
          <Movers moves={pulse.global_indices_change_pct} />
        </Panel>
      </div>
      <p className="note">As of {momentShort(pulse.as_of)}, refreshed every 30 seconds.</p>
    </div>
  )
}

function Movers({ moves }: { moves: Record<string, number> }) {
  const rows = Object.entries(moves).sort((a, b) => b[1] - a[1])
  const widest = Math.max(0.01, ...rows.map(([, move]) => Math.abs(move)))
  return (
    <ul className="movers">
      {rows.map(([name, move]) => (
        <li key={name}>
          <span>{name.replace(/_/g, ' ')}</span>
          <Swing value={move} widest={widest} />
          <b className={tone(move)}>{change(move)}</b>
        </li>
      ))}
    </ul>
  )
}
