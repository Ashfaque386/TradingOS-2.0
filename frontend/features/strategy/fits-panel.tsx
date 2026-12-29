'use client'

import { useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs, Stat, Stats } from '@/components/ui/figures'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { type FitRow, type FitWay, getMoneyFits } from '@/lib/api'
import { FIT_FILTERS, type FitFilter, fitRows, fitWords } from '@/lib/fits'
import { dayLong, rupees } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

/** Every F&O name against the money limits, at the last closing prices: what one share, one future and one
 * option trade take. The desk runs the same check, so a name nothing fits never takes a place on its list. */
export function MoneyFitsPanel() {
  const { data, error, refresh } = usePolling(getMoneyFits, { intervalMs: 600_000 })
  const [filter, setFilter] = useState<FitFilter>('options')
  const [typed, setTyped] = useState('')
  const [picked, setPicked] = useState<string | null>(null)

  if (!data) return error ? <ErrorNotice message={`What fits your money is not loading: ${error}`} onRetry={() => void refresh()} /> : null
  const title = 'What fits your money'
  if (!data.day) return <Panel title={title}><Empty>No closing prices are kept yet. They are read from NSE every trading day at 7:30 PM.</Empty></Panel>
  const rows = fitRows(data.rows, filter, typed)
  const shown = rows.find((row) => row.symbol === picked)
  return (
    <Panel title={title} note={`One lot of each F&O name at NSE’s closing prices of ${dayLong(data.day)}, against your limits: ${rupees(data.max_loss)} the most a trade may lose, ${rupees(data.position)} the most it may hold.`} className="fits">
      <Stats label={`Of ${data.counts.names} names`}>
        <Stat lead label={`of ${data.counts.names} names have an option trade that fits`}>{data.counts.options}</Stat>
        <Stat label="have a future that fits">{data.counts.futures}</Stat>
        <Stat label="fit as shares">{data.counts.shares}</Stat>
      </Stats>
      <div className="fits-filter">
        <Segments calm label="Which names" value={filter} options={FIT_FILTERS} onChange={setFilter} />
        <input className="ui-input" type="search" aria-label="Find a name" placeholder="Find a name" value={typed} onChange={(event) => setTyped(event.target.value)} />
      </div>
      {rows.length === 0 ? (
        <Empty>{typed.trim() ? `No name here holds “${typed.trim()}”.` : 'None, with your limits as they are.'}</Empty>
      ) : (
        <ScrollBox label={title}>
          <table className="data-table fits-table">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col" className="num wide-only">Price</th>
                <th scope="col" className="num wide-only">Lot</th>
                <th scope="col" className="num">Option, going up</th>
                <th scope="col" className="num">Option, going down</th>
                <th scope="col" className="num">Future</th>
                <th scope="col" className="num wide-only">Shares</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.symbol} className="row-pick" data-picked={row.symbol === picked || undefined} onClick={() => setPicked(row.symbol)}>
                  <th scope="row"><button type="button" aria-pressed={row.symbol === picked} onClick={(event) => { event.stopPropagation(); setPicked(row.symbol) }}>{row.symbol}</button></th>
                  <td className="num wide-only">{rupees(row.price)}</td>
                  <td className="num wide-only">{row.lot}</td>
                  <Cell way={row.up} />
                  <Cell way={row.down} />
                  <Cell way={row.future} />
                  <Cell way={row.share} className="wide-only" />
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollBox>
      )}
      <p className="note">An option’s figure is the most one lot can lose, costs included; for NIFTY and BANKNIFTY it is what one lot costs to buy. A future’s is what one lot is worth, which is how your position limit counts it.</p>
      {shown ? <Why row={shown} /> : rows.length > 0 && <p className="note">Pick a name to read the trade, or why nothing fits.</p>}
    </Panel>
  )
}

function Cell({ way, className = '' }: { way: FitWay; className?: string }) {
  return <td className={`num ${className} ${way.fits ? '' : 'fits-no'}`.trim()}>{fitWords(way)}</td>
}

function Why({ row }: { row: FitRow }) {
  return (
    <div aria-live="polite">
      <h3>{row.symbol}</h3>
      <Pairs label={`${row.symbol}, each way of trading it`}>
        <Pair name="Option, going up">{row.up.words}</Pair>
        <Pair name="Option, going down">{row.down.words}</Pair>
        <Pair name="Future">{row.future.words}</Pair>
        <Pair name="Shares">{row.share.words}</Pair>
      </Pairs>
    </div>
  )
}
