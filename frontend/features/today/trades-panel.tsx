'use client'

import type { Lane, OrchestratorTrade } from '@/lib/api'
import { many, profit, rupees, tone } from '@/lib/format'
import { EXIT_WORDS, PLAYBOOK_LABEL, book, clock12, stopToTarget, tradeAt, tradeWhat } from '@/lib/today'

const pct = (x: number | undefined) => (x === undefined ? '—' : `${Math.round(x * 100)}%`)

// The day's trades: each one's stop-to-target bar with where its price is, the odds it was taken on,
// and what it made. In a replay, as they stood at the replay's clock.
export function TradesPanel({ trades, minute, lanes }: { trades: OrchestratorTrade[]; minute: number | null; lanes: Lane[] }) {
  const byLane = new Map(lanes.map((l) => [l.symbol, l]))
  const now = [...trades].sort((a, b) => (a.entry_at < b.entry_at ? -1 : 1)).map((t) => tradeAt(t, minute, byLane.get(t.symbol)))
  const shown = now.filter((t) => t !== null)
  const total = book(now)
  if (!shown.length) return null

  return (
    <>
      <p className="trade-sum">
        {many(total.taken, 'trade')}, {total.open} open, {total.won} of {total.taken - total.open} won.{' '}
        <b className={tone(total.net)}>{profit(total.net)}</b> after costs{total.unpriced ? `, ${total.unpriced} not yet valued` : ''}.
      </p>
      <ol className="trade-list">
        {shown.map(({ trade: t, open, price, pnl }) => {
          const long = t.side === 'buy'
          const derivative = t.instrument !== 'equity'
          const o = t.odds
          return (
            <li key={t.id}>
              <div className="trade-top">
                <b className="trade-name">{t.symbol}</b>
                <span className={`tag tag-small ${long ? 'tag-up' : 'tag-down'}`}>{long ? 'Long' : 'Short'}</span>
                {derivative && <span className="tag tag-small">{t.instrument === 'future' ? 'Future' : 'Options'}</span>}
                {t.modelled && <span className="tag tag-small tag-warn">Modelled price</span>}
                {open && <span className="tag tag-small tag-accent">Open</span>}
                <span className="trade-made">
                  <strong className={tone(pnl)}>{profit(pnl)}</strong>
                  <small>{pnl === null ? 'valued at its exit' : open ? 'at the latest close' : 'after costs'}</small>
                </span>
              </div>
              <p>
                {PLAYBOOK_LABEL[t.playbook]}, {clock12(t.entry_at)}:{' '}
                {derivative
                  ? <>{tradeWhat(t)}{t.entry_value !== null && (t.instrument === 'future'
                      ? <>, {long ? 'bought' : 'sold'} at {rupees(t.entry_value, 2)}</>
                      : <>, {rupees(Math.abs(t.entry_value), 2)} a unit {t.entry_value >= 0 ? 'paid' : 'taken in'}</>)}</>
                  : <>{long ? 'bought' : 'sold short'} {t.quantity} at {rupees(t.entry_price, 2)}</>}
                {t.modelled && t.price_source && <>. {t.price_source}</>}
              </p>
              <TradeBar trade={t} price={price} label={`Stop ${rupees(t.stop, 2)}, entry ${rupees(t.entry_price, 2)}, target ${rupees(t.target, 2)}; ${open ? 'now' : 'out at'} ${rupees(price, 2)}`} />
              <div className="trade-ends">
                <span>{derivative ? `${t.symbol} stop` : 'Stop'} {rupees(t.stop, 2)}</span>
                <span>{open ? `now ${rupees(price, 2)}` : `${EXIT_WORDS[t.exit_reason ?? 'session_end']}, ${rupees(price, 2)}${t.exit_at ? ` at ${clock12(t.exit_at)}` : ''}`}</span>
                <span>Target {rupees(t.target, 2)}</span>
              </div>
              {o.p_target !== undefined && (
                <div className="trade-odds">
                  <div aria-hidden="true">
                    <i className="up" style={{ width: pct(o.p_target), left: 0 }} />
                    <i className="down" style={{ width: pct(o.p_stop), left: pct(o.p_target) }} />
                    <i style={{ width: pct(o.p_neither), left: pct((o.p_target ?? 0) + (o.p_stop ?? 0)) }} />
                  </div>
                  <p>
                    Its odds before the trade: {pct(o.p_target)} target first, {pct(o.p_stop)} stop first, {pct(o.p_neither)} neither by 3:10 PM
                    {' '}({(o.replays ?? 0).toLocaleString('en-IN')} replays of {o.pool_sessions} sessions, seed {o.seed}).
                  </p>
                </div>
              )}
            </li>
          )
        })}
      </ol>
      <p className="note">A simulation is not a prediction, and a stop is a plan, not a guarantee.</p>
    </>
  )
}

/** A trade between its stop (left) and its target (right): where it got in, and where its price is. */
export function TradeBar({ trade, price, label }: { trade: Pick<OrchestratorTrade, 'stop' | 'target' | 'entry_price' | 'side'>; price: number; label: string }) {
  const entry = stopToTarget(trade, trade.entry_price)
  const ahead = (price - trade.entry_price) * (trade.side === 'buy' ? 1 : -1) >= 0
  return (
    <div className="trade-bar" role="img" aria-label={label}>
      <span className="trade-risk" style={{ width: `${entry}%` }} />
      <span className="trade-reward" style={{ left: `${entry}%`, width: `${100 - entry}%` }} />
      <span className="trade-in" style={{ left: `${entry}%` }} />
      <span className={`trade-now ${ahead ? 'trade-now-up' : 'trade-now-down'}`} style={{ left: `${stopToTarget(trade, price)}%` }} />
    </div>
  )
}
