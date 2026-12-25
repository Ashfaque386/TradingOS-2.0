'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { Empty } from '@/components/ui/panel'
import { LaneChart } from '@/features/today/lane-chart'
import { TradeBar } from '@/features/today/trades-panel'
import { type OrchestratorTrade, getLanes, getOrchestratorDecisions } from '@/lib/api'
import { dayNamed, profit, results, rupees, tone } from '@/lib/format'
import { rMultiple } from '@/lib/journal'
import { EXIT_WORDS, PLAYBOOK_LABEL, agentName, clock12, minutesOf, tradeAt, tradeWhat } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'

/** One trade in full: its day's chart, what it was planned to do and did, and the decisions behind it. */
export function TradeDetail({ trade: t, onClose }: { trade: OrchestratorTrade; onClose: () => void }) {
  const lanes = usePolling(() => getLanes([t.symbol], t.day), { intervalMs: 600_000 })
  const decisions = usePolling(() => getOrchestratorDecisions({ day: t.day, limit: 1000 }), { intervalMs: 600_000 })
  const until = t.exit_at ? minutesOf(t.exit_at) + 1 : 24 * 60
  const trail = (decisions.data ?? [])
    .filter((d) => d.symbol === t.symbol && minutesOf(d.at) >= minutesOf(t.entry_at) - 1 && minutesOf(d.at) <= until)
    .reverse()
  const lane = lanes.data?.lanes[0]
  const now = tradeAt(t, null)
  const price = t.exit_price ?? t.mark_price ?? t.entry_price
  return (
    <section className="trade-detail" aria-label={`${t.symbol}, ${dayNamed(t.day)}`}>
      <header>
        <h3>{t.symbol}, {t.side === 'buy' ? 'bought' : 'sold short'} on {dayNamed(t.day)}</h3>
        <button type="button" className="btn btn-small" onClick={onClose}>Close</button>
      </header>
      {lanes.error && <ErrorNotice message={`The chart is not available: ${lanes.error}`} />}
      {lane?.bars.length
        ? <LaneChart lane={lane} uptoMinute={minutesOf('15:30')} trades={now ? [now] : []} height={190} axis />
        : !lanes.error && <Empty role="status">{lanes.data ? 'No prices are kept for this day.' : 'Loading the chart…'}</Empty>}
      <TradeBar trade={t} price={price} label={`Stop ${rupees(t.stop, 2)}, entry ${rupees(t.entry_price, 2)}, target ${rupees(t.target, 2)}, ${t.exit_price === null ? 'now' : 'out at'} ${rupees(price, 2)}`} />
      <div className="cols cols-half trade-facts">
        <Pairs>
          <Pair name="Playbook">{PLAYBOOK_LABEL[t.playbook]}</Pair>
          <Pair name="Traded">{tradeWhat(t)}</Pair>
          <Pair name="In">{rupees(t.entry_price, 2)} at {clock12(t.entry_at)}</Pair>
          <Pair name="Out">{t.exit_price === null || !t.exit_at ? 'Still open' : `${rupees(t.exit_price, 2)} at ${clock12(t.exit_at)}, ${EXIT_WORDS[t.exit_reason ?? 'session_end']}`}</Pair>
        </Pairs>
        <Pairs>
          <Pair name="Stop and target">{rupees(t.stop, 2)}, {rupees(t.target, 2)}</Pair>
          {t.odds.p_target !== undefined && <Pair name="Odds before it">{Math.round((t.odds.p_target ?? 0) * 100)}% target first, {Math.round((t.odds.p_stop ?? 0) * 100)}% stop first</Pair>}
          <Pair name="Costs">{rupees(t.costs, 2)}</Pair>
          <Pair name="After costs" tone={tone(now?.pnl)}>{profit(now?.pnl, 2)}{rMultiple(t) !== null && `, ${results(rMultiple(t))}`}</Pair>
        </Pairs>
      </div>
      {t.modelled && t.price_source && <p className="note">{t.price_source}</p>}
      {trail.length > 0 && (
        <details className="more" open>
          <summary>Why it was taken, step by step</summary>
          <ol className="trail">
            {trail.map((d) => <li key={d.id}><b>{agentName(d.agent)}</b><time dateTime={d.at}>{clock12(d.at)}</time><p>{d.reason}</p></li>)}
          </ol>
        </details>
      )}
    </section>
  )
}
