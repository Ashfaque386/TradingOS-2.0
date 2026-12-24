'use client'

import { type PortfolioRiskMetrics, type PortfolioSummary, getPortfolioRiskMetrics, getPortfolioSummary } from '@/lib/api'
import { ErrorNotice } from '@/components/ui/error-notice'
import { section } from '@/lib/errors'
import { money } from '@/lib/portfolio-view'
import { PLAYBOOK_LABEL } from '@/lib/today'
import { indiaStamp } from '@/lib/time'
import { usePolling } from '@/lib/use-polling'

const INSTRUMENT: Record<string, string> = { equity: 'Cash', future: 'Futures', option: 'Options' }

function rupees(x: number | null | undefined): string {
  return x === null || x === undefined ? '—' : `₹${x.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
}

// The book today, from the orchestrator's own trades (one pipeline): what paper and live made after
// costs, what is open and what it ties up, and the broker's margin. Nothing here places a trade.
export default function PortfolioPage() {
  const { data, refresh } = usePolling(
    async () => {
      const [summary, risk] = await Promise.all([section(getPortfolioSummary, 'the summary'), section(getPortfolioRiskMetrics, 'the exposure')])
      return { summary, risk }
    },
    { intervalMs: 30_000 },
  )
  const summary: PortfolioSummary | null = data?.summary.data ?? null
  const risk: PortfolioRiskMetrics | null = data?.risk.data ?? null

  return (
    <div className="journal">
      <header className="journal-head">
        <div>
          <h1>Portfolio</h1>
          <p className="today-sub">Today&apos;s book from the orchestrator&apos;s trades, paper and live: what closed trades made after costs, what is open and what it ties up, and the broker&apos;s margin.</p>
        </div>
      </header>
      {data?.summary.error && <ErrorNotice message={data.summary.error} onRetry={() => void refresh()} />}
      {summary && (
        <>
          <p className="today-sub">As of {indiaStamp(summary.as_of)} India time. The playbooks are {summary.playbooks_on ? 'trading' : 'watching only'}, on {summary.mode.replace('_', ' ')}.</p>
          <dl className="journal-totals" aria-label="Today's book">
            <div><dt>Paper P&amp;L today, after costs</dt><dd className={summary.paper_realized_pnl_today > 0 ? 'up' : summary.paper_realized_pnl_today < 0 ? 'down' : ''}>{money(summary.paper_realized_pnl_today)}</dd></div>
            <div><dt>Paper trades open</dt><dd>{summary.paper_open_position_count}</dd></div>
            <div><dt>Live P&amp;L today, after costs</dt><dd className={summary.live_realized_pnl_today > 0 ? 'up' : summary.live_realized_pnl_today < 0 ? 'down' : ''}>{money(summary.live_realized_pnl_today)}</dd></div>
            <div><dt>Live trades open</dt><dd>{summary.live_position_count}</dd></div>
            <div><dt>Broker margin available</dt><dd>{summary.broker_configured ? rupees(summary.available_margin) : '—'}</dd></div>
            <div><dt>Margin used</dt><dd>{summary.broker_configured ? rupees(summary.used_margin) : 'no broker'}</dd></div>
          </dl>
        </>
      )}
      {data?.risk.error && <ErrorNotice message={data.risk.error} onRetry={() => void refresh()} />}
      {risk && (
        <section aria-labelledby="exposure-title">
          <h2 id="exposure-title">What the open trades tie up</h2>
          <p className="today-sub">
            {risk.open_position_count === 0
              ? 'No trade is open.'
              : `${risk.open_position_count} open, ${rupees(risk.total_exposure)} in all; the largest is ${risk.largest_position_concentration_pct?.toFixed(1)}% of it.`}
            {risk.margin_utilization_pct !== null && ` The broker's margin is ${risk.margin_utilization_pct.toFixed(1)}% used.`}
          </p>
          {risk.exposure_by_position.length > 0 && (
            <table className="journal-table">
              <thead><tr><th scope="col">Trade</th><th scope="col">Mode</th><th scope="col">Playbook</th><th scope="col">With</th><th scope="col">Ties up</th></tr></thead>
              <tbody>
                {risk.exposure_by_position.map((e) => (
                  <tr key={`${e.mode}-${e.symbol}-${e.playbook}`}>
                    <th scope="row">{e.symbol}</th>
                    <td>{e.mode}</td>
                    <td>{PLAYBOOK_LABEL[e.playbook as keyof typeof PLAYBOOK_LABEL] ?? e.playbook}</td>
                    <td>{INSTRUMENT[e.instrument] ?? e.instrument}</td>
                    <td>{rupees(e.exposure)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      )}
    </div>
  )
}
