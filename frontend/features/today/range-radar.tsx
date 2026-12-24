'use client'

import type { Lane } from '@/lib/api'
import { type Breakout, RADAR, clock12, minutesOf, radarAngle, radarRadius, sessionDone, versusRange } from '@/lib/today'

const TRAIL = 6
const C = 2 * Math.PI * RADAR.clock

// The range radar: a spoke for each watched stock. The ring is each stock's opening range, so a dot
// outside it has broken out above and one in its hole has broken below; the last half-hour trails
// behind it. A ripple marks a breakout as it happens. The outer arc fills as the session runs.
export function RangeRadar({ lanes, uptoMinute, breakouts }: { lanes: Lane[]; uptoMinute: number; breakouts: Breakout[] }) {
  const hit = new Map(breakouts.filter((b) => minutesOf(b.at) <= uptoMinute).map((b) => [b.symbol, b]))
  const rows = lanes.map((lane, i) => {
    const closed = lane.bars.filter((b) => minutesOf(b[0]) + 5 <= uptoMinute)
    const range = lane.opening_range && uptoMinute >= minutesOf('09:30') ? lane.opening_range : null
    const last = closed.at(-1)?.[4] ?? null
    return { lane, i, closed, range, last, vs: last !== null ? versusRange(last, range) : null }
  })
  const counts = { above: 0, below: 0, inside: 0 }
  for (const r of rows) if (r.vs && r.vs.where !== 'unknown') counts[r.vs.where] += 1
  const n = lanes.length
  return (
    <figure className="radar">
      <svg
        viewBox="-310 -310 620 620"
        role="img"
        aria-label={`Each watched stock against its opening range at ${clock12(uptoMinute)}: ${counts.above} above, ${counts.below} below, ${counts.inside} inside`}
      >
        <circle className="radar-band" r={RADAR.mid + RADAR.half} />
        <circle className="radar-hole" r={RADAR.mid - RADAR.half} />
        <circle className="radar-edge" r={RADAR.mid + RADAR.half} />
        <circle className="radar-edge" r={RADAR.mid - RADAR.half} />
        <circle className="radar-clock" r={RADAR.clock} />
        <circle
          className="radar-progress motion-essential"
          r={RADAR.clock}
          strokeDasharray={C}
          strokeDashoffset={C * (1 - sessionDone(uptoMinute))}
          transform="rotate(-90)"
        />
        {rows.map(({ lane, i, closed, range, last }) => {
          const a = radarAngle(i, n)
          const b = hit.get(lane.symbol)
          const tone = b ? (b.side === 'sell' ? 'down' : 'up') : 'flat'
          const r = last !== null ? radarRadius(last, range) : RADAR.mid
          const cos = Math.cos(a)
          const anchor = Math.abs(cos) < 0.2 ? 'middle' : cos > 0 ? 'start' : 'end'
          return (
            <g key={lane.symbol}>
              <line className="radar-spoke" x1={cos * RADAR.min} y1={Math.sin(a) * RADAR.min} x2={cos * RADAR.max} y2={Math.sin(a) * RADAR.max} />
              <text className={`radar-label radar-${tone}`} x={cos * RADAR.labels} y={Math.sin(a) * RADAR.labels + 4} textAnchor={anchor}>
                {lane.symbol}
              </text>
              {range && closed.slice(-TRAIL - 1, -1).map((bar) => {
                const tr = radarRadius(bar[4], range)
                return <circle key={bar[0]} className={`radar-trail radar-fill-${tone}`} cx={cos * tr} cy={Math.sin(a) * tr} r={3} />
              })}
              {b && (
                <circle key={b.at} className={`radar-ripple radar-stroke-${tone}`} cx={cos * r} cy={Math.sin(a) * r} r={10} />
              )}
              {last !== null && (
                <circle className={`radar-dot radar-fill-${tone}`} cx={cos * r} cy={Math.sin(a) * r} r={7} />
              )}
            </g>
          )
        })}
        <text className="radar-time" y={4} textAnchor="middle">{clock12(uptoMinute)}</text>
        <text className="radar-share" y={26} textAnchor="middle">{Math.round(sessionDone(uptoMinute) * 100)}% of the session</text>
      </svg>
      <figcaption className="radar-key">
        <span><i className="radar-key-ring" />The ring: the opening range</span>
        <span><i className="radar-key-up" />Outside: broke out above ({counts.above} now)</span>
        <span><i className="radar-key-down" />In the hole: broke below ({counts.below} now)</span>
      </figcaption>
    </figure>
  )
}
