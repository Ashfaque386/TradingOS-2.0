'use client'

import Link from 'next/link'
import { useState } from 'react'
import { Panel } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import type { Lane } from '@/lib/api'
import { change, rupees } from '@/lib/format'
import { type Breakout, type TradeNow, clock12, minutesOf, versusRange } from '@/lib/today'
import { LaneChart } from './lane-chart'
import { RangeRadar } from './range-radar'

// The stocks being watched, each against its opening range: as a list, or all at once on the radar
// (not on a phone, where the radar's names would be too small to read).
export function WatchedStocks({ lanes, uptoMinute, breakouts, trades, children }: { lanes: Lane[]; uptoMinute: number; breakouts: Breakout[]; trades: TradeNow[]; children?: React.ReactNode }) {
  const [view, setView] = useState<'list' | 'radar'>('list')
  const hit = new Map(breakouts.filter((b) => minutesOf(b.at) <= uptoMinute).map((b) => [b.symbol, b]))
  return (
    <Panel
      title="Stocks watched"
      note={view === 'list' ? 'The shaded band is each stock’s opening range, the line its price. A breakout is a match, not a trade.' : 'Outside the ring a stock is above its opening range; in the hole it is below.'}
      actions={lanes.length > 0 && <div className="wide-only"><Segments calm label="Show the stocks as" value={view} onChange={setView} options={[{ id: 'list', label: 'List' }, { id: 'radar', label: 'Radar' }]} /></div>}
    >
      {children}
      {lanes.length > 0 && view === 'radar' && <RangeRadar lanes={lanes} uptoMinute={uptoMinute} breakouts={breakouts} />}
      {lanes.length > 0 && view === 'list' && (
        <ul className="lanes">
          {lanes.map((lane) => {
            const breakout = hit.get(lane.symbol)
            const last = lane.bars.filter((b) => minutesOf(b[0]) + 5 <= uptoMinute).at(-1)
            const range = uptoMinute >= minutesOf('09:30') ? lane.opening_range : null
            const at = last ? versusRange(last[4], range) : null
            return (
              <li key={lane.symbol}>
                <Link href={`/markets/stock?symbol=${encodeURIComponent(lane.symbol)}`}>{lane.symbol}</Link>
                <LaneChart lane={lane} uptoMinute={uptoMinute} breakout={breakout} trades={trades} />
                <span className="lane-price">{last ? rupees(last[4], 2) : '—'}</span>
                <span className="lane-where">
                  <b className={at?.where === 'above' ? 'up' : at?.where === 'below' ? 'down' : ''}>
                    {!range ? 'Range forming' : at?.where === 'above' ? `${change(at.pct)} above` : at?.where === 'below' ? `${change(-at.pct)} below` : 'Inside'}
                  </b>
                  {breakout ? `Broke ${breakout.side === 'buy' ? 'above' : 'below'}, ${clock12(breakout.at)}` : range ? 'No breakout' : ''}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </Panel>
  )
}
