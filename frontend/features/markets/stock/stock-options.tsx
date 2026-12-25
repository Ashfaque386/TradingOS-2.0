'use client'

import { type CSSProperties, useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pager } from '@/components/ui/pager'
import { Empty, ScrollBox } from '@/components/ui/panel'
import { ApiError, type LiveOptionChain, getLiveOptionChain, getLiveOptionExpiries, getOptionUnderlyings, listInstruments } from '@/lib/api'
import { clockOf, dayShort, rupees } from '@/lib/format'
import { nearTheMoney } from '@/lib/option-chain'
import { useQuery } from '@/lib/use-query'

/** The option chain as the broker has it now, and the contracts on its list. */
export function StockOptions({ symbol }: { symbol: string }) {
  return (
    <div className="options">
      <Chain symbol={symbol} />
      <Contracts symbol={symbol} />
    </div>
  )
}

/** No broker, or a broker without option chains, is a state to explain, not a failure to retry. */
async function orWhy<T>(ask: () => Promise<T>): Promise<{ got: T; why: null } | { got: null; why: string }> {
  try {
    return { got: await ask(), why: null }
  } catch (err) {
    if (err instanceof ApiError && err.status === 503) return { got: null, why: 'No broker is connected, so there is no live chain to show. Connect one in Settings.' }
    if (err instanceof ApiError && err.status === 422) return { got: null, why: `The connected broker has no option chain to give: ${err.message.replace(/\.+$/, '')}.` }
    throw err
  }
}

function Chain({ symbol }: { symbol: string }) {
  const [chosen, setChosen] = useState<string | null>(null)
  const [every, setEvery] = useState(false)
  const expiries = useQuery(`expiries:${symbol}`, () => orWhy(() => getLiveOptionExpiries(symbol)))
  const dates = expiries.data?.got ?? []
  const expiry = chosen && dates.includes(chosen) ? chosen : (dates[0] ?? null)
  const chain = useQuery(`chain:${symbol}:${expiry}`, () => orWhy(() => getLiveOptionChain(symbol, expiry as string)), { enabled: expiry !== null })
  const live = chain.data?.got?.expiry === expiry ? chain.data!.got : null
  const why = expiries.data?.why ?? chain.data?.why ?? null
  const error = expiries.error ?? chain.error

  return (
    <section aria-label="Live option chain">
      <div className="part-head">
        <div>
          <h3>Live option chain</h3>
          <p className="note">
            {live
              ? `From ${live.broker.charAt(0).toUpperCase()}${live.broker.slice(1)} at ${clockOf(chain.lastUpdated)}.${live.underlying_ltp === null ? '' : ` ${symbol} is at ${rupees(live.underlying_ltp, 2)}.`}`
              : 'Open interest, implied volatility and the last price, from your broker.'}
          </p>
        </div>
        {dates.length > 0 && (
          <div className="fields">
            <label>
              Expiry
              <select className="field-box" value={expiry ?? ''} onChange={(event) => setChosen(event.target.value)}>
                {dates.map((d) => <option key={d} value={d}>{dayShort(d)}</option>)}
              </select>
            </label>
            <button type="button" className="btn" onClick={() => void chain.refresh()}>Refresh</button>
          </div>
        )}
      </div>
      {error && <ErrorNotice message={`The option chain could not be loaded: ${error}`} onRetry={() => void (expiries.error ? expiries.refresh() : chain.refresh())} />}
      {why && <Empty role="status">{why}</Empty>}
      {!error && !why && expiries.data && dates.length === 0 && <Empty>The broker lists no option expiry for {symbol}.</Empty>}
      {!error && !why && (!expiries.data || (expiry && !live)) && <Empty role="status">Loading the chain…</Empty>}
      {live && (live.entries.length === 0 ? <Empty>The broker returned no strikes for this expiry.</Empty> : <Strikes chain={live} every={every} />)}
      {live && live.entries.length > 21 && (
        <button type="button" className="btn btn-small" aria-pressed={every} onClick={() => setEvery((e) => !e)}>{every ? 'Show the strikes near the price' : `Show all ${live.entries.length} strikes`}</button>
      )}
    </section>
  )
}

function Strikes({ chain, every }: { chain: LiveOptionChain; every: boolean }) {
  const entries = every ? chain.entries : nearTheMoney(chain.entries, chain.atm_strike)
  const most = Math.max(1, ...entries.flatMap((e) => [e.call_oi ?? 0, e.put_oi ?? 0]))
  const share = (oi: number | null) => ({ '--share': `${((oi ?? 0) / most) * 100}%` }) as CSSProperties
  const estimated = entries.some((e) => (e.call_iv === null && e.call_iv_computed !== null) || (e.put_iv === null && e.put_iv_computed !== null))
  return (
    <>
      <div className="table-wrap" role="region" aria-label="Strikes, scrolls sideways" tabIndex={0}>
        <table className="data-table chain-table">
          <thead>
            <tr>
              <th scope="col" className="num">Call open interest</th>
              <th scope="col" className="num wide-only">Call IV</th>
              <th scope="col" className="num">Call price</th>
              <th scope="col">Strike</th>
              <th scope="col" className="num">Put price</th>
              <th scope="col" className="num wide-only">Put IV</th>
              <th scope="col" className="num">Put open interest</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => {
              const atm = chain.atm_strike !== null && e.strike === chain.atm_strike
              return (
                <tr key={e.strike} data-atm={atm || undefined}>
                  <td className="num oi-call" style={share(e.call_oi)}>{count(e.call_oi)}</td>
                  <Iv real={e.call_iv} worked={e.call_iv_computed} />
                  <td className="num">{rupees(e.call_ltp, 2)}</td>
                  <th scope="row">{e.strike.toLocaleString('en-IN')}{atm && <span className="tag tag-small tag-accent">At the money</span>}</th>
                  <td className="num">{rupees(e.put_ltp, 2)}</td>
                  <Iv real={e.put_iv} worked={e.put_iv_computed} />
                  <td className="num oi-put" style={share(e.put_oi)}>{count(e.put_oi)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {estimated && <p className="note">≈ is worked out here from the price (Black-Scholes): the broker does not report it.</p>}
    </>
  )
}

const count = (value: number | null) => (value === null ? '—' : value.toLocaleString('en-IN'))

function Iv({ real, worked }: { real: number | null; worked: number | null }) {
  return <td className="num wide-only">{real !== null ? `${real.toFixed(1)}%` : worked !== null ? `≈ ${worked.toFixed(1)}%` : '—'}</td>
}

const PAGE = 100

function Contracts({ symbol }: { symbol: string }) {
  const [page, setPage] = useState(1)
  const underlyings = useQuery('option-underlyings', getOptionUnderlyings)
  const has = underlyings.data?.includes(symbol) ?? false
  const contracts = useQuery(`options:${symbol}:${page}`, () => listInstruments({ instrumentType: 'option', underlying: symbol, limit: PAGE, offset: (page - 1) * PAGE }), { enabled: has })
  const error = underlyings.error ?? contracts.error
  const total = contracts.data?.total ?? 0
  return (
    <section aria-label="Contracts on the broker’s list">
      <div className="part-head">
        <div>
          <h3>Contracts on the broker’s list</h3>
          <p className="note">Every {symbol} option that can be traded, with its lot size.</p>
        </div>
      </div>
      {error && <ErrorNotice message={`Could not load the options of ${symbol}: ${error}`} onRetry={() => void (underlyings.error ? underlyings.refresh() : contracts.refresh())} />}
      {!error && underlyings.data && !has && <Empty>The list held here has no {symbol} options.</Empty>}
      {!error && (!underlyings.data || (has && !contracts.data)) && <Empty role="status">Loading…</Empty>}
      {contracts.data && total > 0 && (
        <>
          <ScrollBox label="Option contracts">
            <table className="data-table" aria-label={`${symbol} option contracts`}>
              <thead>
                <tr><th scope="col">Contract</th><th scope="col" className="num">Strike</th><th scope="col">Type</th><th scope="col">Expires</th><th scope="col" className="num">Lot</th><th scope="col" className="num">Smallest price step</th></tr>
              </thead>
              <tbody>
                {contracts.data.items.map((o) => (
                  <tr key={o.symbol}>
                    <th scope="row">{o.symbol}</th>
                    <td className="num">{o.strike_price?.toLocaleString('en-IN') ?? '—'}</td>
                    <td>{o.option_type === 'CE' ? 'Call' : o.option_type === 'PE' ? 'Put' : (o.option_type ?? '—')}</td>
                    <td>{dayShort(o.expiry_date)}</td>
                    <td className="num">{o.lot_size.toLocaleString('en-IN')}</td>
                    <td className="num">{rupees(o.tick_size, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
          {total > PAGE && <Pager total={total} page={page} size={PAGE} noun="contracts" onPage={setPage} />}
        </>
      )}
    </section>
  )
}
