'use client'

import type { OrchestratorDecision } from '@/lib/api'
import { clock12, minutesOf, ribbonBounds, ribbonPct, ribbonPhases } from '@/lib/today'

const MIDDLE = ['09:15', '11:00', '13:00', '14:45', '15:30']

// The trading day, 8:30 AM to 6 PM (longer for an evening special session): its phases as bands, a pin
// for each decision where it happened, and a marker for now. The phases come from the session.
export function DayRibbon({
  nowMinute,
  session,
  decisions,
}: {
  nowMinute: number | null
  session: { opens: string; closes: string; kind?: 'regular' | 'special' } | null
  decisions: OrchestratorDecision[]
}) {
  const phases = ribbonPhases(session)
  const { from, to } = ribbonBounds(phases)
  const span = minutesOf(to) - minutesOf(from)
  const at = (t: number | string) => ribbonPct(t, from, to)
  const ticks = [from, ...MIDDLE.filter((t) => minutesOf(t) > minutesOf(from) && minutesOf(t) < minutesOf(to)), to]
  const pins = decisions.filter(
    (d) => (d.step === 'setup' && d.verdict === 'triggered') || d.step === 'watchlist' || d.step === 'state',
  )
  const inView = nowMinute !== null && nowMinute >= minutesOf(from) && nowMinute <= minutesOf(to)
  return (
    <div className="day-ribbon" aria-hidden="true">
      <div className="day-bands">
        {phases.map((p, i) => (
          <div
            key={p.state}
            className={`day-band day-band-${p.state} ${nowMinute !== null && p.to <= nowMinute ? 'day-band-past' : ''}`}
            style={{ marginLeft: i === 0 ? `${((p.from - minutesOf(from)) / span) * 100}%` : undefined, width: `${((p.to - p.from) / span) * 100}%` }}
          >
            <span>{p.label}</span>
          </div>
        ))}
        {pins.map((d) => (
          <span
            key={d.id}
            className={`day-pin ${d.verdict === 'triggered' ? (d.details.side === 'sell' ? 'day-pin-down' : 'day-pin-up') : 'day-pin-info'}`}
            style={{ left: `${at(d.at)}%` }}
            title={`${clock12(d.at)}${d.symbol ? ` ${d.symbol}` : ''}`}
          />
        ))}
      </div>
      {inView && (
        // past two thirds of the way, the label goes on the line's left so it never runs off the page
        <div className={`day-now motion-essential ${at(nowMinute) > 66 ? 'day-now-end' : ''}`} style={{ left: `${at(nowMinute)}%` }}>
          <span>Now {clock12(nowMinute)}</span>
        </div>
      )}
      <div className="day-scale">
        {ticks.map((t, i) => (
          <span
            key={t}
            className={i === 0 ? 'first' : i === ticks.length - 1 ? 'last' : ''}
            style={{ left: `${at(t)}%` }}
          >
            {clock12(t).replace(':00', '')}
          </span>
        ))}
      </div>
    </div>
  )
}
