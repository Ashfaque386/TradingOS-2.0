import { useId } from 'react'
import type { ScreenerSymbol } from '@/lib/api'
import { formatIstTime, formatPrice } from '@/lib/screener-board'
import { liquidityName } from '@/lib/screener-chart'

/** Every level on the chart, in figures. */
export function StockLevels({ data }: { data: ScreenerSymbol }) {
  const levels = [
    ...data.resistance.map((l) => ({ side: 'Resistance', ...l })),
    ...data.support.map((l) => ({ side: 'Support', ...l })),
  ]
  return (
    <div className="levels">
      <Levels
        title="Order blocks"
        empty="No order block in this session."
        head={['Block', 'Zone', 'Formed', 'Tested', 'Mitigated']}
        rows={data.order_blocks.map((b) => [
          `${b.direction > 0 ? 'Demand' : 'Supply'}, ${b.status}${b.has_fvg ? ', fair-value gap' : ''}`,
          `${formatPrice(b.bottom)}\u00a0to\u00a0${formatPrice(b.top)}`,
          b.prior_session ? 'Day before' : formatIstTime(b.formed_at),
          formatIstTime(b.tested_at),
          formatIstTime(b.mitigated_at),
        ])}
      />
      <Levels
        title="Liquidity"
        empty="No liquidity level in this session."
        head={['Level', 'Side', 'Price', 'Status', 'Since', 'Event']}
        rows={data.liquidity.map((l) => [
          liquidityName(l.kind),
          l.side === 'buy' ? 'Buy, above' : 'Sell, below',
          formatPrice(l.level),
          l.status[0].toUpperCase() + l.status.slice(1),
          l.known_at ? formatIstTime(l.known_at) : 'Before the open',
          formatIstTime(l.event_at),
        ])}
      />
      <Levels
        title="Support and resistance"
        empty="No level near the last price."
        head={['Side', 'Price', 'Why']}
        rows={levels.map((l) => [l.side, formatPrice(l.price), l.reasons.join(', ')])}
      />
      <Levels
        title="Structure"
        empty="No break of structure in this session."
        head={['Event', 'Direction', 'Level', 'At']}
        rows={data.structure.map((e) => [
          e.kind === 'choch' ? 'Change of character' : 'Break of structure',
          e.direction > 0 ? '▲\u00a0Bullish' : '▼\u00a0Bearish',
          formatPrice(e.level),
          formatIstTime(e.at),
        ])}
      />
    </div>
  )
}

function Levels({ title, head, rows, empty }: { title: string; head: string[]; rows: string[][]; empty: string }) {
  const headingId = useId()
  return (
    <div>
      <h3 id={headingId}>{title}</h3>
      {rows.length === 0 ? (
        <p className="empty">{empty}</p>
      ) : (
        <div className="table-wrap level-table" role="region" aria-labelledby={headingId} tabIndex={0}>
          <table className="data-table">
            <thead>
              <tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
