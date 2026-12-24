'use client'

import type { Lane, OrchestratorTrade } from '@/lib/api'
import { EXIT_WORDS, PLAYBOOK_LABEL, book, clock12, inr, stopToTarget, tradeAt, tradeWhat } from '@/lib/today'

function rupees(x: number): string {
  return `${x >= 0 ? '+' : '−'}₹${Math.abs(x).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
}

function pct(x: number | undefined): string {
  return x === undefined ? '—' : `${Math.round(x * 100)}%`
}

// The playbooks' paper trades: each one's stop-to-target bar with where its price is, the odds the
// Time Machine gave it before any money was risked, and its P&L. In a replay, as they stood at the
// replay's clock.
export function TradesPanel({
  trades,
  minute,
  lanes,
  playbooksOn,
}: {
  trades: OrchestratorTrade[]
  minute: number | null
  lanes: Lane[]
  playbooksOn: boolean
}) {
  const byLane = new Map(lanes.map((l) => [l.symbol, l]))
  const now = [...trades]
    .sort((a, b) => (a.entry_at < b.entry_at ? -1 : 1))
    .map((t) => tradeAt(t, minute, byLane.get(t.symbol)))
  const shown = now.filter((t) => t !== null)
  const total = book(now)

  if (!shown.length) {
    return (
      <p className="chatter-empty">
        {playbooksOn
          ? 'No trade yet. A setup has to pass its exit plan, its odds, its size and the risk checks first.'
          : 'The playbooks are off, so setups are noted, not traded. Turn on "Trade the playbooks on paper" in Settings > Operating values.'}
      </p>
    )
  }

  return (
    <div className="trades">
      <dl className="trades-total">
        <div><dt>trades</dt><dd>{total.taken}</dd></div>
        <div><dt>open</dt><dd>{total.open}</dd></div>
        <div><dt>won</dt><dd>{total.won} of {total.taken - total.open}</dd></div>
        <div>
          <dt>P&amp;L after costs{total.unpriced ? `, ${total.unpriced} not yet valued` : ''}</dt>
          <dd className={total.net > 0 ? 'up' : total.net < 0 ? 'down' : ''}>{rupees(total.net)}</dd>
        </div>
      </dl>
      <ol className="trades-list">
        {shown.map(({ trade: t, open, price, pnl }) => {
          const long = t.side === 'buy'
          const derivative = t.instrument !== 'equity'
          const at = stopToTarget(t, price)
          const entry = stopToTarget(t, t.entry_price)
          const o = t.odds
          return (
            <li key={t.id} className={open ? 'trades-open' : ''}>
              <div className="trades-head">
                <span className="trades-sym">{t.symbol}</span>
                <span className={`trades-side ${long ? 'trades-long' : 'trades-short'}`}>{long ? 'Long' : 'Short'}</span>
                {derivative && <span className="trades-kind">{t.instrument === 'future' ? 'Future' : 'Options'}</span>}
                {t.modelled && (
                  <span className="trades-modelled" title={t.price_source ?? undefined}>
                    modelled
                  </span>
                )}
                <span className="trades-pnl-wrap">
                  <strong className={pnl === null ? '' : pnl > 0 ? 'up' : pnl < 0 ? 'down' : ''}>{pnl === null ? '—' : rupees(pnl)}</strong>
                  <small>{pnl === null ? 'valued at its exit' : open ? 'open, marked to the latest close' : 'after costs'}</small>
                </span>
              </div>
              <p className="trades-what">
                {PLAYBOOK_LABEL[t.playbook]}, {clock12(t.entry_at)}:{' '}
                {derivative
                  ? <>{tradeWhat(t)}{t.entry_value !== null && (t.instrument === 'future'
                      ? <>, {long ? 'bought' : 'sold'} at ₹{inr(t.entry_value)}</>
                      : <>, ₹{inr(Math.abs(t.entry_value))} a unit {t.entry_value >= 0 ? 'paid' : 'taken in'}</>)}</>
                  : <>{long ? 'bought' : 'sold short'} {t.quantity} at ₹{inr(t.entry_price)}</>}
              </p>
              {t.modelled && t.price_source && <p className="trades-source">{t.price_source}</p>}
              <div
                className="trades-bar"
                role="img"
                aria-label={`Stop ₹${inr(t.stop)}, entry ₹${inr(t.entry_price)}, target ₹${inr(t.target)}; ${open ? 'now' : 'out at'} ₹${inr(price)}`}
              >
                <span className="trades-bar-risk" style={{ width: `${entry}%` }} />
                <span className="trades-bar-reward" style={{ left: `${entry}%`, width: `${100 - entry}%` }} />
                <span className="trades-bar-entry" style={{ left: `${entry}%` }} />
                <span className={`trades-bar-now ${(price - t.entry_price) * (long ? 1 : -1) >= 0 ? 'up' : 'down'}`} style={{ left: `${at}%` }} />
              </div>
              <div className="trades-ends">
                <span>{derivative ? `${t.symbol} stop` : 'stop'} ₹{inr(t.stop)}</span>
                <span>{open ? `now ₹${inr(price)}` : `${EXIT_WORDS[t.exit_reason ?? 'session_end']}, ₹${inr(price)}${t.exit_at ? ` at ${clock12(t.exit_at)}` : ''}`}</span>
                <span>target ₹{inr(t.target)}</span>
              </div>
              {o.p_target !== undefined && (
                <div className="trades-odds">
                  <div className="trades-odds-bar" aria-hidden="true">
                    <span className="odds-target" style={{ width: pct(o.p_target) }} />
                    <span className="odds-stop" style={{ width: pct(o.p_stop) }} />
                    <span className="odds-neither" style={{ width: pct(o.p_neither) }} />
                  </div>
                  <p>
                    Before the trade, the Time Machine gave it {pct(o.p_target)} target first, {pct(o.p_stop)} stop first,{' '}
                    {pct(o.p_neither)} neither by 3:10 PM ({(o.replays ?? 0).toLocaleString('en-IN')} replays of {o.pool_sessions} sessions, seed {o.seed}).
                  </p>
                </div>
              )}
            </li>
          )
        })}
      </ol>
      <p className="floor-note">Paper trades. A simulation is not a prediction, and a stop is a plan, not a guarantee.</p>
    </div>
  )
}
