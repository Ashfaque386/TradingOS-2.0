import { Meter, Pair, Pairs } from '@/components/ui/figures'
import { Panel } from '@/components/ui/panel'
import type { FoUnderlying, ScreenerSymbol } from '@/lib/api'
import { change, many, rupees } from '@/lib/format'
import { componentBars, formatRatio } from '@/lib/screener-board'
import { versusRange } from '@/lib/today'

const SIDE_TONE = { above: 'up', below: 'down', inside: '', unknown: '' } as const

/** The stock's own facts: against its opening range and the day's average price, and what its strength is
 * made of. The opening range is the one the Screener marked, never worked out again here. */
export function WhereItStands({ data, company }: { data: ScreenerSymbol; company: FoUnderlying | null }) {
  const level = (kind: string) => data.liquidity.find((l) => l.kind === kind)?.level
  const [low, high] = [level('or_low'), level('or_high')]
  const range: [number, number] | null = low !== undefined && high !== undefined ? [low, high] : null
  const at = versusRange(data.last_price, range)
  const fromVwap = data.vwap ? ((data.last_price - data.vwap) / data.vwap) * 100 : null
  const { score } = data
  return (
    <Panel title="Where it stands">
      <Pairs>
        <Pair name="Opening range">{range ? `${rupees(range[0], 2)} to ${rupees(range[1], 2)}` : 'Not marked'}</Pair>
        {range && (
          <Pair name="Price now" tone={SIDE_TONE[at.where]}>{at.where === 'inside' ? 'Inside the range' : `${change(at.where === 'below' ? -at.pct : at.pct)} ${at.where} it`}</Pair>
        )}
        <Pair name="Day’s average price (VWAP)" tone={fromVwap === null ? '' : fromVwap >= 0 ? 'up' : 'down'}>{data.vwap === null ? '—' : `${rupees(data.vwap, 2)}, price ${change(fromVwap)}`}</Pair>
        <Pair name="Volume against usual">{score.rvol === null ? '—' : `${formatRatio(score.rvol)}×`}</Pair>
        <Pair name="Average minute’s range (ATR)">{data.atr_1m === null ? '—' : rupees(data.atr_1m, 2)}</Pair>
        <Pair name="Straightness of the move">{score.efficiency_ratio === null ? '—' : `${formatRatio(score.efficiency_ratio)} of 1`}</Pair>
        {company?.lot_size && <Pair name="F&O lot">{many(company.lot_size, 'share')}{company.lot_month ? ` (${company.lot_month})` : ''}</Pair>}
      </Pairs>
      <h3 className="panel-sub">What its strength is made of</h3>
      <ul className="strength-parts">
        {componentBars(score.components, score.missing).map((bar) => (
          <li key={bar.key}>
            <span>{bar.label === 'OI' ? 'Open interest' : bar.label}</span>
            {bar.percent === null ? <small>Not computed</small> : <><Meter share={bar.percent / 100} /><b>{bar.percent}</b></>}
          </li>
        ))}
      </ul>
    </Panel>
  )
}
