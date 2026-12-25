'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs, Stat, Stats } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel } from '@/components/ui/panel'
import { getPortfolioRiskMetrics, getPortfolioSummary } from '@/lib/api'
import { section } from '@/lib/errors'
import { many, momentShort, profit, rupees, tone } from '@/lib/format'
import { PLAYBOOK_LABEL } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'

const INSTRUMENT: Record<string, string> = { equity: 'Shares', future: 'Futures', option: 'Options' }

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
  const summary = data?.summary.data ?? null
  const risk = data?.risk.data ?? null

  return (
    <div className="view">
      <PageHeader title="Portfolio">What today&apos;s trades made, what is open now, and the broker&apos;s margin.</PageHeader>
      {data?.summary.error && <ErrorNotice message={data.summary.error} onRetry={() => void refresh()} />}
      {!data && <Empty role="status">Reading the book…</Empty>}
      {summary && (
        <>
          <Stats label="Today's book">
            <Stat lead label="Paper, after costs" tone={tone(summary.paper_realized_pnl_today)}>{profit(summary.paper_realized_pnl_today)}</Stat>
            <Stat label="paper trades open">{summary.paper_open_position_count}</Stat>
            <Stat label="live, after costs" tone={tone(summary.live_realized_pnl_today)}>{profit(summary.live_realized_pnl_today)}</Stat>
            <Stat label="live trades open">{summary.live_position_count}</Stat>
          </Stats>
          <p className="note">As of {momentShort(summary.as_of)} India time. The playbooks are {summary.playbooks_on ? 'trading' : 'watching only'}, on {summary.mode.replace('_', ' ')}.</p>
        </>
      )}
      {data?.risk.error && <ErrorNotice message={data.risk.error} onRetry={() => void refresh()} />}
      <div className="cols">
        {risk && (
          <Panel
            title="What the open trades tie up"
            note={
              risk.open_position_count === 0
                ? 'No trade is open.'
                : `${risk.open_position_count} open, ${rupees(risk.total_exposure)} in all; the largest is ${risk.largest_position_concentration_pct?.toFixed(1)}% of it.`
            }
          >
            {risk.exposure_by_position.length > 0 ? (
              <div className="table-wrap" role="region" aria-label="Open trades" tabIndex={0}>
                <table className="data-table">
                  <thead><tr><th scope="col">Trade</th><th scope="col">Mode</th><th scope="col">Playbook</th><th scope="col">With</th><th scope="col" className="num">Ties up</th></tr></thead>
                  <tbody>
                    {risk.exposure_by_position.map((e) => (
                      <tr key={`${e.mode}-${e.symbol}-${e.playbook}`}>
                        <th scope="row">{e.symbol}</th>
                        <td>{e.mode === 'live' ? 'Live' : 'Paper'}</td>
                        <td>{PLAYBOOK_LABEL[e.playbook as keyof typeof PLAYBOOK_LABEL] ?? e.playbook}</td>
                        <td>{INSTRUMENT[e.instrument] ?? e.instrument}</td>
                        <td className="num">{rupees(e.exposure)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <Empty>Each open trade shows here with the money it holds. Everything is closed by 3:10 PM.</Empty>}
          </Panel>
        )}
        {summary && (
          <Panel title="At the broker" note={summary.broker_configured ? undefined : 'No broker is connected.'}>
            <Pairs>
              <Pair name="Margin available">{summary.broker_configured ? rupees(summary.available_margin) : '—'}</Pair>
              <Pair name="Margin used">{summary.broker_configured ? `${rupees(summary.used_margin)}${risk?.margin_utilization_pct != null ? `, ${risk.margin_utilization_pct.toFixed(1)}%` : ''}` : '—'}</Pair>
              <Pair name="Trades open at it">{many(summary.live_position_count, 'trade')}</Pair>
            </Pairs>
          </Panel>
        )}
      </div>
    </div>
  )
}
