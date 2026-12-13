'use client'

import type { Lane } from '@/lib/api'
import { type Breakout, type TradeNow, clock12, inr, laneScale, minutesOf, versusRange } from '@/lib/today'

const W = 980
const LABEL_W = 150
const PRICE_W = 120
const LANE_H = 58
const TOP = 22
const OPEN = minutesOf('09:15')
const CLOSE = minutesOf('15:30')
const AXIS = ['09:15', '10:30', '11:45', '13:00', '14:15', '15:30']

const x = (minute: number) => LABEL_W + ((minute - OPEN) / (CLOSE - OPEN)) * (W - LABEL_W - PRICE_W)

// One lane a stock: the shaded band is its opening range, the line its price (5-minute closes),
// drawing as the session runs; a breakout is marked where it happened, with the agent's note. A
// trade shows its entry (a triangle pointing its way), its stop and target while open, and its exit.
export function LiveLanes({ lanes, uptoMinute, breakouts, trades = [] }: { lanes: Lane[]; uptoMinute: number; breakouts: Breakout[]; trades?: TradeNow[] }) {
  const height = TOP + lanes.length * LANE_H + 6
  const nowX = x(Math.min(Math.max(uptoMinute, OPEN), CLOSE))
  const hit = new Map(breakouts.map((b) => [b.symbol, b]))
  return (
    <div className="lanes">
      <svg viewBox={`0 0 ${W} ${height}`} role="img" aria-label="Each watched stock's price against its opening range">
        {AXIS.map((t) => (
          <text key={t} className="lanes-axis" x={x(minutesOf(t))} y={14} textAnchor="middle">
            {clock12(t)}
          </text>
        ))}
        {uptoMinute > OPEN && <line className="lanes-now motion-essential" x1={nowX} x2={nowX} y1={TOP - 4} y2={height - 4} />}
        {lanes.map((lane, i) => {
          const y0 = TOP + i * LANE_H
          const bars = lane.bars.filter((b) => minutesOf(b[0]) + 5 <= uptoMinute)
          const mine = trades.filter((t) => t.trade.symbol === lane.symbol)
          const { lo, hi } = laneScale(lane, uptoMinute, mine.filter((t) => t.open).flatMap((t) => [t.trade.stop, t.trade.target]))
          const y = (price: number) => y0 + LANE_H - 8 - ((price - lo) / (hi - lo)) * (LANE_H - 16)
          const last = bars.at(-1)
          const b = hit.get(lane.symbol)
          const side = b && minutesOf(b.at) <= uptoMinute ? b.side : null
          const path = bars.map((bar, j) => `${j ? 'L' : 'M'}${x(minutesOf(bar[0]) + 5).toFixed(1)},${y(bar[4]).toFixed(1)}`).join(' ')
          const range = lane.opening_range && uptoMinute >= minutesOf('09:30') ? lane.opening_range : null
          const vs = last ? versusRange(last[4], range) : null
          return (
            <g key={lane.symbol}>
              <line className="lanes-sep" x1={0} x2={W} y1={y0 + LANE_H} y2={y0 + LANE_H} />
              <text className="lanes-sym" x={12} y={y0 + 25}>{lane.symbol}</text>
              <text className="lanes-sub" x={12} y={y0 + 42}>
                {side && b ? `${side === 'buy' ? 'broke out above' : 'broke below'} at ${clock12(b.at)}` : range ? 'no breakout yet' : 'range forming'}
              </text>
              {range && (
                <rect className="lanes-range" x={x(OPEN)} width={Math.max(0, nowX - x(OPEN))} y={y(range[1])} height={Math.max(1, y(range[0]) - y(range[1]))} />
              )}
              {path && <path className={`lanes-line ${side === 'buy' ? 'lanes-up' : side === 'sell' ? 'lanes-down' : ''}`} d={path} />}
              {side && b && (
                <circle className={side === 'buy' ? 'lanes-dot-up' : 'lanes-dot-down'} cx={x(minutesOf(b.at))} cy={y(b.price ?? last?.[4] ?? lo)} r={4.5} />
              )}
              {mine.map(({ trade: t, open }) => {
                const ex = x(minutesOf(t.entry_at))
                const ey = y(t.entry_price)
                const up = t.side === 'buy'
                return (
                  <g key={t.id}>
                    {open && (
                      <>
                        <line className="lanes-stop" x1={ex} x2={nowX} y1={y(t.stop)} y2={y(t.stop)} />
                        <line className="lanes-target" x1={ex} x2={nowX} y1={y(t.target)} y2={y(t.target)} />
                      </>
                    )}
                    <path className={up ? 'lanes-entry-up' : 'lanes-entry-down'} d={up ? `M${ex},${ey - 7} l6,10 h-12 z` : `M${ex},${ey + 7} l6,-10 h-12 z`}>
                      <title>{`${up ? 'Bought' : 'Sold short'} ${t.quantity} at ₹${inr(t.entry_price)}, ${clock12(t.entry_at)}`}</title>
                    </path>
                    {!open && t.exit_at && t.exit_price !== null && (
                      <rect className={(t.net_pnl ?? 0) >= 0 ? 'lanes-exit-win' : 'lanes-exit-loss'} x={x(minutesOf(t.exit_at)) - 4} y={y(t.exit_price) - 4} width={8} height={8}>
                        <title>{`Out at ₹${inr(t.exit_price)}, ${clock12(t.exit_at)}`}</title>
                      </rect>
                    )}
                  </g>
                )
              })}
              {last && (
                <>
                  <circle className="lanes-head" cx={x(minutesOf(last[0]) + 5)} cy={y(last[4])} r={3.5} />
                  <text className="lanes-price" x={W - 10} y={y0 + 25} textAnchor="end">₹{inr(last[4])}</text>
                  <text className={`lanes-vs ${vs?.where === 'above' ? 'lanes-vs-up' : vs?.where === 'below' ? 'lanes-vs-down' : ''}`} x={W - 10} y={y0 + 42} textAnchor="end">
                    {vs?.where === 'above' ? `${vs.pct.toFixed(2)}% above` : vs?.where === 'below' ? `${vs.pct.toFixed(2)}% below` : vs?.where === 'inside' ? 'inside the range' : ''}
                  </text>
                </>
              )}
            </g>
          )
        })}
      </svg>
    </div>
  )
}
