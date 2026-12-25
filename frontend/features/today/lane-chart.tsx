'use client'

import type { Lane } from '@/lib/api'
import { rupees } from '@/lib/format'
import { type Breakout, type TradeNow, clock12, laneScale, minutesOf } from '@/lib/today'
import { useWidth } from '@/lib/use-width'

const OPEN = minutesOf('09:15')
const CLOSE = minutesOf('15:30')
const RANGE_SET = minutesOf('09:30')
const AXIS = ['09:15', '11:00', '13:00', '14:45', '15:30']

/**
 * One stock's session: the shaded band is its opening range, the line its 5-minute closes. A breakout
 * is a dot where it happened; a trade shows its entry (a triangle pointing its way), its stop and
 * target while open, and its exit (a square). Drawn at its real width, so nothing in it is ever scaled.
 */
export function LaneChart({ lane, uptoMinute, breakout, trades = [], height = 40, axis = false }: { lane: Lane; uptoMinute: number; breakout?: Breakout; trades?: TradeNow[]; height?: number; axis?: boolean }) {
  const [box, width] = useWidth<HTMLDivElement>(420, 80)
  const foot = axis ? 22 : 0
  const x = (minute: number) => 4 + ((Math.min(Math.max(minute, OPEN), CLOSE) - OPEN) / (CLOSE - OPEN)) * (width - 8)
  const bars = lane.bars.filter((b) => minutesOf(b[0]) + 5 <= uptoMinute)
  const mine = trades.filter((t) => t.trade.symbol === lane.symbol)
  const { lo, hi } = laneScale(lane, uptoMinute, mine.filter((t) => t.open || axis).flatMap((t) => [t.trade.stop, t.trade.target]))
  const y = (price: number) => 4 + (height - 8) * (1 - (price - lo) / (hi - lo))
  const range = lane.opening_range && uptoMinute >= RANGE_SET ? lane.opening_range : null
  const hit = breakout && minutesOf(breakout.at) <= uptoMinute ? breakout : null
  const end = x(uptoMinute)
  const last = bars.at(-1)
  return (
    <div ref={box} className="lane-chart">
      <svg width={width} height={height + foot} role="img" aria-label={`${lane.symbol}: ${last ? `last ${rupees(last[4], 2)}` : 'no price yet'}${range ? `, opening range ${rupees(range[0], 2)} to ${rupees(range[1], 2)}` : ''}`}>
        {range && <rect className="lane-range" x={x(OPEN)} width={Math.max(0, end - x(OPEN))} y={y(range[1])} height={Math.max(1.5, y(range[0]) - y(range[1]))} />}
        {bars.length > 0 && <polyline className={`lane-line ${hit ? (hit.side === 'buy' ? 'lane-up' : 'lane-down') : ''}`} points={bars.map((b) => `${x(minutesOf(b[0]) + 5).toFixed(1)},${y(b[4]).toFixed(1)}`).join(' ')} />}
        {hit && <circle className={hit.side === 'buy' ? 'lane-dot-up' : 'lane-dot-down'} cx={x(minutesOf(hit.at))} cy={y(hit.price ?? last?.[4] ?? lo)} r={4} />}
        {mine.map(({ trade: t, open }) => {
          const ex = x(minutesOf(t.entry_at))
          const ey = y(t.entry_price)
          const up = t.side === 'buy'
          const until = open ? end : t.exit_at ? x(minutesOf(t.exit_at)) : end
          return (
            <g key={t.id}>
              {(open || axis) && (
                <>
                  <line className="lane-stop" x1={ex} x2={until} y1={y(t.stop)} y2={y(t.stop)} />
                  <line className="lane-target" x1={ex} x2={until} y1={y(t.target)} y2={y(t.target)} />
                </>
              )}
              <path className={up ? 'lane-dot-up lane-ringed' : 'lane-dot-down lane-ringed'} d={up ? `M${ex},${ey - 7} l6,10 h-12 z` : `M${ex},${ey + 7} l6,-10 h-12 z`}>
                <title>{`${up ? 'Bought' : 'Sold short'} at ${rupees(t.entry_price, 2)}, ${clock12(t.entry_at)}`}</title>
              </path>
              {!open && t.exit_at && t.exit_price !== null && (
                <rect className={(t.net_pnl ?? 0) >= 0 ? 'lane-exit-won' : 'lane-exit-lost'} x={x(minutesOf(t.exit_at)) - 4} y={y(t.exit_price) - 4} width={8} height={8}>
                  <title>{`Out at ${rupees(t.exit_price, 2)}, ${clock12(t.exit_at)}`}</title>
                </rect>
              )}
            </g>
          )
        })}
        {axis && AXIS.filter((_, i) => width > 460 || i % 2 === 0).map((t, i, all) => (
          <text key={t} x={x(minutesOf(t))} y={height + 17} textAnchor={i === 0 ? 'start' : i === all.length - 1 ? 'end' : 'middle'}>{clock12(t)}</text>
        ))}
      </svg>
    </div>
  )
}
