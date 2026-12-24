'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { getAgentsWork } from '@/lib/api'
import { usePolling } from '@/lib/use-polling'

const NAMES: Record<string, string> = {
  'market-analyst': 'Market analyst', 'backtesting-agent': 'Backtesting', 'portfolio-manager-agent': 'Portfolio manager',
  'risk-manager': 'Risk manager', 'execution-agent': 'Execution', 'news-agent': 'News agent', 'evaluator': 'Evaluator',
  'screener-agent': 'Screener', 'scheduler-agent': 'Scheduler', 'ceo-agent': 'CEO',
  'options-strategy-agent': 'Options strategy', 'data-ingestion-agent': 'Data ingestion', 'notification-agent': 'Notifications',
  'macro-agent': 'Macro calendar', 'fundamentals-agent': 'Fundamentals', 'post-trade-review-agent': 'Post-trade review',
  'memory-agent': 'Memory', 'optimization-agent': 'Optimization (research)', 'audit-agent': 'Audit', 'investor-reporting-agent': 'Investor reporting',
}

// What each agent did for the orchestrator today, from the decision log: how many decisions, which
// steps, and the latest one in its own words.
export function TodaysWork() {
  const work = usePolling(() => getAgentsWork(), { intervalMs: 30_000 })
  return (
    <section className="todays-work" aria-labelledby="todays-work-title">
      <h2 id="todays-work-title">Today&apos;s work for the orchestrator</h2>
      {work.error && <ErrorNotice message={`Today's work is not loading: ${work.error}`} onRetry={() => void work.refresh()} />}
      {work.data && work.data.length === 0 && <p className="chatter-empty">No agent has decided anything today yet. The orchestrator&apos;s day starts at the pre-open.</p>}
      {work.data && work.data.length > 0 && (
        <ul>
          {work.data.map((a) => (
            <li key={a.agent}>
              <strong>{NAMES[a.agent] ?? a.agent}</strong>
              <span>{a.decisions} decision{a.decisions === 1 ? '' : 's'}: {Object.entries(a.steps).map(([s, n]) => `${s.replace('_', ' ')} ${n}`).join(', ')}</span>
              <small>{a.last_at ? `${new Date(a.last_at).toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' })}: ` : ''}{a.last.slice(0, 220)}</small>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
