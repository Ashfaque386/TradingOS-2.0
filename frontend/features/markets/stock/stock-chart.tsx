'use client'

import { type PointerEvent, useMemo, useState } from 'react'
import { Empty, Panel } from '@/components/ui/panel'
import type { ScreenerSymbol } from '@/lib/api'
import { formatDay, formatIstTime, formatPrice } from '@/lib/screener-board'
import { chartLayout, chartSummary } from '@/lib/screener-chart'
import { useWidth } from '@/lib/use-width'

const LAYERS = [
  { id: 'blocks', label: 'Order blocks' },
  { id: 'liquidity', label: 'Liquidity' },
  { id: 'levels', label: 'Support and resistance' },
] as const
type LayerId = (typeof LAYERS)[number]['id']

/** The session's one-minute candles with what the Screener found on them. Each kind of level can be put
 * away, and the line above the chart reads out the minute under the pointer (the last one otherwise). */
export function StockChart({ data }: { data: ScreenerSymbol }) {
  const [box, width] = useWidth<HTMLDivElement>(860, 280)
  const [hidden, setHidden] = useState<LayerId[]>([])
  const [at, setAt] = useState<number | null>(null)
  const height = width < 600 ? 300 : 430
  const layout = useMemo(() => chartLayout(data, width, height), [data, width, height])
  const shows = (id: LayerId) => !hidden.includes(id)
  const index = at !== null && at < data.bars.length ? at : data.bars.length - 1
  const bar = data.bars[index]

  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    if (!layout) return
    const x = event.clientX - event.currentTarget.getBoundingClientRect().left
    const slot = (layout.plot.right - layout.plot.left) / data.bars.length
    const i = Math.floor((x - layout.plot.left) / slot)
    setAt(i >= 0 && i < data.bars.length ? i : null)
  }

  return (
    <Panel
      title={data.source === 'live' ? 'Today, minute by minute' : `Session of ${formatDay(data.source)}, not live`}
      note="Zones in the rising colour are demand, in the falling colour supply. A broken line has been swept, broken or is only a level."
      actions={
        <div className="layer-toggles" role="group" aria-label="Show on the chart">
          {LAYERS.map((layer) => (
            <button key={layer.id} type="button" aria-pressed={shows(layer.id)} onClick={() => setHidden((had) => (had.includes(layer.id) ? had.filter((id) => id !== layer.id) : [...had, layer.id]))}>
              <i className={`layer-${layer.id}`} aria-hidden="true" />
              {layer.label}
            </button>
          ))}
        </div>
      }
    >
      {bar && (
        <p className="candle-read">
          <b>{formatIstTime(bar[0])}</b>
          <span>Open {formatPrice(bar[1])}</span>
          <span>High {formatPrice(bar[2])}</span>
          <span>Low {formatPrice(bar[3])}</span>
          <span className={bar[4] >= bar[1] ? 'up' : 'down'}>Close {formatPrice(bar[4])}</span>
          <span>Volume {bar[5].toLocaleString('en-IN')}</span>
        </p>
      )}
      <div ref={box}>
        {layout ? (
          <svg
            className="market-svg"
            viewBox={`0 0 ${layout.width} ${layout.height}`}
            width={layout.width}
            height={layout.height}
            role="img"
            aria-label={chartSummary(data)}
            onPointerMove={onPointerMove}
            onPointerLeave={() => setAt(null)}
          >
            {layout.priceTicks.map((t) => (
              <g key={`p${t.label}`}>
                <line className="grid" x1={layout.plot.left} x2={layout.plot.right} y1={t.y} y2={t.y} />
                <text x={layout.plot.right + 6} y={t.y + 4}>{t.label}</text>
              </g>
            ))}
            {layout.timeTicks.map((t) => (
              <text key={`t${t.x}`} x={t.x} y={layout.plot.bottom + 17} textAnchor="middle">{t.label}</text>
            ))}
            {shows('blocks') && layout.zones.map((z, i) => (
              <rect
                key={`z${i}`}
                className={`${z.direction > 0 ? 'zone-demand' : 'zone-supply'}${z.status === 'mitigated' ? ' zone-mitigated' : ''}`}
                x={z.x1}
                y={Math.min(z.y1, z.y2)}
                width={Math.max(z.x2 - z.x1, 1)}
                height={Math.max(Math.abs(z.y2 - z.y1), 1)}
              >
                <title>{z.label}</title>
              </rect>
            ))}
            {shows('levels') && layout.levels.map((l, i) => (
              <line key={`l${i}`} className={`line-${l.tone} dashed`} x1={l.x1} x2={l.x2} y1={l.y} y2={l.y}>
                <title>{`${l.label} at ${formatPrice(l.price)}`}</title>
              </line>
            ))}
            {shows('liquidity') && layout.liquidity.map((l, i) => (
              <line key={`q${i}`} className={`line-liquidity${l.dashed ? ' dashed' : ''}`} x1={l.x1} x2={l.x2} y1={l.y} y2={l.y}>
                <title>{`${l.label} at ${formatPrice(l.price)}`}</title>
              </line>
            ))}
            {layout.candles.map((c) => (
              <g key={c.index} className={c.up ? 'candle-up' : 'candle-down'}>
                <line x1={c.x} x2={c.x} y1={c.yHigh} y2={c.yLow} />
                <rect x={c.x - c.width / 2} y={c.yTop} width={c.width} height={Math.max(c.yBottom - c.yTop, 1)} />
              </g>
            ))}
            {at !== null && layout.candles[at] && <line className="chart-hair" x1={layout.candles[at].x} x2={layout.candles[at].x} y1={layout.plot.top} y2={layout.plot.bottom} />}
          </svg>
        ) : (
          <Empty>No bars to draw.</Empty>
        )}
      </div>
      {layout && layout.offChart.length > 0 && (
        <details className="more">
          <summary>{layout.offChart.length === 1 ? '1 level is' : `${layout.offChart.length} levels are`} outside the prices drawn</summary>
          <ul className="off-chart">
            {layout.offChart.map((o, i) => <li key={i}><b>{formatPrice(o.price)}</b> {o.side === 'above' ? '▲ above' : '▼ below'}: {o.label}</li>)}
          </ul>
        </details>
      )}
    </Panel>
  )
}
