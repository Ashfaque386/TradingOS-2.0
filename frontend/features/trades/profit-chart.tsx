'use client'

import { useState } from 'react'
import { Empty } from '@/components/ui/panel'
import { dayMonth, many, profit, rupees } from '@/lib/format'
import { rupeeTicks } from '@/lib/journal'
import { clock12 } from '@/lib/today'
import { useWidth } from '@/lib/use-width'

const PAD = { left: 64, right: 14, top: 14, bottom: 28 }

/** The running profit after costs, trade after trade: `at` is when each closed, or only its day where
 * the time was not kept. Drawn at its real width, so its words stay readable. */
export function ProfitChart({ points, height: tall = 260 }: { points: { at: string; symbol: string; equity: number }[]; height?: number }) {
  const [box, width] = useWidth<HTMLDivElement>(640)
  const [near, setNear] = useState<number | null>(null)
  if (points.length < 2) return <Empty>The line draws once two trades have closed.</Empty>
  const height = width < 480 ? Math.min(tall, 230) : tall
  const values = [0, ...points.map((p) => p.equity)]
  const low = Math.min(...values)
  const high = Math.max(...values)
  const room = (high - low || 1) * 0.06
  const x = (i: number) => PAD.left + (i / points.length) * (width - PAD.left - PAD.right)
  const y = (v: number) => PAD.top + (1 - (v - low + room) / (high - low + 2 * room || 1)) * (height - PAD.top - PAD.bottom)
  const line = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ')
  const last = points[points.length - 1]
  const shown = near === null ? points.length - 1 : near
  const at = points[shown]
  const way = last.equity >= 0 ? 'up' : 'down'
  return (
    <div ref={box} className="profit-chart">
      <svg
        width={width}
        height={height}
        role="img"
        aria-label={`Running profit after costs over ${many(points.length, 'trade')}, ending at ${profit(last.equity)}`}
        onMouseMove={(e) => {
          const inside = e.clientX - e.currentTarget.getBoundingClientRect().left
          const i = Math.round(((inside - PAD.left) / (width - PAD.left - PAD.right)) * points.length) - 1
          setNear(Math.max(0, Math.min(points.length - 1, i)))
        }}
        onMouseLeave={() => setNear(null)}
      >
        {rupeeTicks(low - room, high + room).map((v) => (
          <g key={v}>
            <line className={v === 0 ? 'chart-zero' : 'chart-grid'} x1={PAD.left} x2={width - PAD.right} y1={y(v)} y2={y(v)} />
            <text x={PAD.left - 10} y={y(v) + 4} textAnchor="end">{rupees(v)}</text>
          </g>
        ))}
        <polygon className={`profit-fill-${way}`} points={`${x(0)},${y(0)} ${line} ${x(points.length)},${y(0)}`} />
        <polyline className={`profit-line-${way}`} points={line} />
        {near !== null && <line className="chart-hair" x1={x(shown + 1)} x2={x(shown + 1)} y1={PAD.top} y2={height - PAD.bottom} />}
        <circle className={`profit-dot-${way}`} cx={x(shown + 1)} cy={y(at.equity)} r={4.5} />
        <text x={PAD.left} y={height - 8}>{dayMonth(points[0].at)}</text>
        <text x={width - PAD.right} y={height - 8} textAnchor="end">{dayMonth(last.at)}</text>
      </svg>
      <p className="note" aria-hidden="true">After {at.symbol}, {dayMonth(at.at)}{at.at.includes('T') && ` at ${clock12(at.at)}`}: <b className={at.equity > 0 ? 'up' : at.equity < 0 ? 'down' : ''}>{profit(at.equity)}</b></p>
    </div>
  )
}
