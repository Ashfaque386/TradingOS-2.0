'use client'

import { useMemo } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type OrchestratorTrade, getJournal, getOperatingValues, listRiskLimitCatalog } from '@/lib/api'
import { periodStart, totals } from '@/lib/journal'
import { PLAYBOOK_RULES, STEPS, valueWords } from '@/lib/playbooks'
import { usePolling } from '@/lib/use-polling'

function istToday(): string {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10)
}

const SETTINGS = ['orchestrator_playbooks', 'orchestrator_mode', 'orchestrator_instrument', 'orchestrator_target_r', 'orchestrator_min_edge', 'orchestrator_min_expected_r', 'orchestrator_max_cost_r', 'orchestrator_index_instrument', 'orchestrator_stop_buffer_atr', 'orchestrator_allow_short', 'orchestrator_max_trades_per_day']
// the cost guards: unset is off, not unknown
const GUARDS = ['orchestrator_min_expected_r', 'orchestrator_max_cost_r']
const LIMITS = ['orchestrator_capital', 'orchestrator_max_loss_per_trade', 'orchestrator_max_daily_loss', 'orchestrator_max_position_pct']

function Record({ trades }: { trades: OrchestratorTrade[] }) {
  const t = totals(trades)
  if (t.trades === 0) return <span className="today-sub">none closed</span>
  const net = `${t.net >= 0 ? '+' : '−'}₹${Math.abs(t.net).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
  return <span>{t.trades} closed, {t.won} won, {net}{t.avgR === null ? '' : `, ${t.avgR >= 0 ? '+' : ''}${t.avgR.toFixed(2)}R`}</span>
}

// The playbooks: what each looks for, where its stop goes, the steps every trade passes, the
// settings and limits it trades under, and its record over 90 days, paper and live apart.
export function PlaybooksView() {
  const today = istToday()
  const since = periodStart('90d', today)
  const paper = usePolling(() => getJournal(since, today, 'paper'), { intervalMs: 120_000 })
  const live = usePolling(() => getJournal(since, today, 'live'), { intervalMs: 120_000 })
  const values = usePolling(getOperatingValues, { intervalMs: 300_000 })
  const limits = usePolling(listRiskLimitCatalog, { intervalMs: 300_000 })
  const byPlaybook = useMemo(() => {
    const out: Record<string, { paper: OrchestratorTrade[]; live: OrchestratorTrade[] }> = {}
    for (const p of PLAYBOOK_RULES) out[p.id] = { paper: [], live: [] }
    for (const t of paper.data ?? []) out[t.playbook]?.paper.push(t)
    for (const t of live.data ?? []) out[t.playbook]?.live.push(t)
    return out
  }, [paper.data, live.data])

  return (
    <div className="journal research">
      <header className="journal-head">
        <div>
          <h1>Playbooks</h1>
          <p className="today-sub">The setups the orchestrator trades, the rules each follows, the settings and limits it trades under, and what each has done in 90 days. A setup is a match, not a buy: most stop at the odds or the risk budget.</p>
        </div>
      </header>
      {(paper.error || live.error) && <ErrorNotice message={`The record is not loading: ${paper.error ?? live.error}`} onRetry={() => { void paper.refresh(); void live.refresh() }} />}

      <ul className="playbook-cards">
        {PLAYBOOK_RULES.map((p) => (
          <li key={p.id} aria-labelledby={`pb-${p.id}`}>
            <h2 id={`pb-${p.id}`}>{p.name}</h2>
            <dl>
              <div><dt>Looks for</dt><dd>{p.looksFor}</dd></div>
              <div><dt>Stop</dt><dd>{p.stop}</dd></div>
              <div><dt>Paper, 90 days</dt><dd>{paper.data ? <Record trades={byPlaybook[p.id].paper} /> : '…'}</dd></div>
              <div><dt>Live, 90 days</dt><dd>{live.data ? <Record trades={byPlaybook[p.id].live} /> : '…'}</dd></div>
            </dl>
          </li>
        ))}
      </ul>

      <div className="journal-grid">
        <section aria-labelledby="steps-title">
          <h2 id="steps-title">Before every trade</h2>
          <ol className="playbook-steps">{STEPS.map((s) => <li key={s}>{s}</li>)}</ol>
        </section>
        <section aria-labelledby="settings-title">
          <h2 id="settings-title">What they trade under</h2>
          <table className="journal-table">
            <tbody>
              {(values.data?.values ?? []).filter((v) => SETTINGS.includes(v.key)).map((v) => (
                <tr key={v.key}><th scope="row">{v.label}</th><td>{v.value === null && GUARDS.includes(v.key) ? 'off' : valueWords(v.value, v.unit)}</td></tr>
              ))}
              {(limits.data ?? []).filter((l) => LIMITS.includes(l.name)).map((l) => (
                <tr key={l.name}><th scope="row">{l.label} <small>(two people change it)</small></th><td>{valueWords(l.effective, l.unit)}</td></tr>
              ))}
            </tbody>
          </table>
          <p className="today-sub">Settings change in Settings: operating values, and the money limits under Risk limits, where one person stages a change and another confirms it.</p>
        </section>
      </div>
    </div>
  )
}
