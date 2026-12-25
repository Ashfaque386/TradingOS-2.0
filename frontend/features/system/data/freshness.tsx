'use client'

import { useEffect, useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { getFreshness, listInstruments } from '@/lib/api'
import { dayShort, momentShort } from '@/lib/format'
import { isSymbol } from '@/lib/stock-view'
import { useQuery } from '@/lib/use-query'

const PAGE = 50
const KINDS: Record<string, string> = { daily_ohlcv: 'Daily prices', intraday_ohlcv: 'Minute prices' }

/** What is held for one stock, and when it arrived. The stocks are read from the server a page at a time:
 * what is typed finds them there, after a short pause so that each keystroke is not a request. */
export function Freshness({ symbol: chosen, onSymbol }: { symbol: string | null; onSymbol: (symbol: string) => void }) {
  const [typed, setTyped] = useState('')
  const [search, setSearch] = useState('')
  useEffect(() => {
    const id = setTimeout(() => setSearch(typed.trim()), 250)
    return () => clearTimeout(id)
  }, [typed])
  const instruments = useQuery(`instruments:${search}`, () => listInstruments({ q: search || undefined, limit: PAGE }))
  const items = instruments.data?.items ?? []
  const total = instruments.data?.total ?? 0
  const wanted = typed.trim().toUpperCase()
  const openable = wanted !== '' && isSymbol(wanted) && !items.some((i) => i.symbol === wanted)
  // Until one is chosen or something is typed, the first of the list is the one shown.
  const symbol = chosen ?? (typed ? null : items[0]?.symbol) ?? null
  const freshness = useQuery(`freshness:${symbol}`, () => getFreshness(symbol as string), { enabled: symbol !== null })
  const records = freshness.data ?? []

  return (
    <div className="cols cols-pick">
      <Panel title="Pick a stock">
        <div className="fields">
          <label>
            Symbol
            <input
              type="search"
              className="field-box"
              placeholder="Any part of it"
              autoComplete="off"
              spellCheck={false}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
              onKeyDown={(event) => { if (event.key === 'Enter' && wanted !== '' && isSymbol(wanted)) onSymbol(wanted) }}
            />
          </label>
        </div>
        {instruments.error && <ErrorNotice message={`Could not load the instrument list: ${instruments.error}`} onRetry={() => void instruments.refresh()} />}
        <ScrollBox label="Stocks">
          <ul className="stock-list">
            {openable && <li><button type="button" onClick={() => onSymbol(wanted)}>Open {wanted} <small>not on the list</small></button></li>}
            {items.map((i) => <li key={i.symbol}><button type="button" data-listed aria-pressed={i.symbol === symbol} onClick={() => onSymbol(i.symbol)}>{i.symbol}</button></li>)}
          </ul>
        </ScrollBox>
        {total > items.length && <p className="note pick-more">The first {items.length} of {total.toLocaleString('en-IN')}. Type more of the symbol to narrow it.</p>}
      </Panel>
      <Panel title={symbol ? `What is held for ${symbol}` : 'What is held'}>
        {freshness.error && <ErrorNotice message={`Could not load the data held for ${symbol}: ${freshness.error}`} onRetry={() => void freshness.refresh()} />}
        {!freshness.error && records.length === 0 && <Empty role="status">{!symbol ? 'Pick a stock to see what is held for it.' : freshness.data ? `Nothing is held for ${symbol}.` : 'Loading…'}</Empty>}
        {records.length > 0 && (
          <ScrollBox label={`Data held for ${symbol}`} tall>
            <table className="data-table">
              <thead>
                <tr><th scope="col">Day</th><th scope="col">Kind</th><th scope="col" className="num">Rows</th><th scope="col">Arrived</th></tr>
              </thead>
              <tbody>
                {records.map((r, i) => (
                  <tr key={i}>
                    <th scope="row">{dayShort(r.data_date)}</th>
                    <td>{KINDS[r.data_type] ?? r.data_type.replace(/_/g, ' ')}</td>
                    <td className="num">{r.row_count.toLocaleString('en-IN')}</td>
                    <td>{momentShort(r.ingested_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        )}
      </Panel>
    </div>
  )
}
