'use client'

import Link from 'next/link'
import { useMemo } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel } from '@/components/ui/panel'
import { type OperatingValue, type OrchestratorTrade, getJournal, getOperatingValues, listRiskLimitCatalog } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { profit, results, tone } from '@/lib/format'
import { periodStart, totals } from '@/lib/journal'
import { choiceLabel, needsSecondPerson } from '@/lib/operating-values'
import { PLAYBOOK_RULES, STEPS, valueWords } from '@/lib/playbooks'
import { settingsHref } from '@/lib/settings-view'
import { usePolling } from '@/lib/use-polling'
import { MoneyFitsPanel } from './fits-panel'
import { PlaybookSketch } from './playbook-sketch'

// What the page shows of the settings, in the order a person asks about them.
const SETTINGS = ['orchestrator_playbooks', 'orchestrator_mode', 'orchestrator_max_trades_per_day', 'orchestrator_instrument', 'orchestrator_index_instrument', 'orchestrator_allow_short', 'orchestrator_target_r', 'orchestrator_stop_buffer_atr', 'orchestrator_min_edge', 'orchestrator_min_expected_r', 'orchestrator_index_min_expected_r', 'orchestrator_max_cost_r']
// the cost guards: unset is off, not unknown
const GUARDS = ['orchestrator_min_expected_r', 'orchestrator_max_cost_r']
// an index's own; unset, the one for stocks counts
const INDEX_GUARD = 'orchestrator_index_min_expected_r'
const LIMITS = ['orchestrator_capital', 'orchestrator_max_loss_per_trade', 'orchestrator_max_daily_loss', 'orchestrator_max_position_pct', 'orchestrator_max_option_cost']

function settingWords(v: OperatingValue): string {
  if (v.value === null) return v.key === INDEX_GUARD ? 'As for stocks' : GUARDS.includes(v.key) ? 'Off' : '—'
  return v.kind === 'choice' ? choiceLabel(v, String(v.value)) : valueWords(v.value, v.unit)
}

/** The playbooks: what each looks for, its record over 90 days on paper and live, the steps every trade
 * passes, and the settings and limits it trades under. */
export function PlaybooksView() {
  const today = todayInIndia(new Date())
  const since = periodStart('90d', today)
  const paper = usePolling(() => getJournal(since, today, 'paper'), { intervalMs: 120_000 })
  const live = usePolling(() => getJournal(since, today, 'live'), { intervalMs: 120_000 })
  const values = usePolling(getOperatingValues, { intervalMs: 300_000 })
  const limits = usePolling(listRiskLimitCatalog, { intervalMs: 300_000 })
  const settings = useMemo(() => SETTINGS.flatMap((key) => values.data?.values.filter((v) => v.key === key) ?? []), [values.data])
  const ownLimits = useMemo(() => LIMITS.flatMap((name) => limits.data?.filter((l) => l.name === name) ?? []), [limits.data])

  return (
    <div className="view">
      <PageHeader title="Playbooks">The three setups the desk trades. Finding one is a match, not a buy: most stop at the odds or at the day&apos;s risk budget.</PageHeader>
      {(paper.error || live.error) && <ErrorNotice message={`The record is not loading: ${paper.error ?? live.error}`} onRetry={() => { void paper.refresh(); void live.refresh() }} />}

      <div className="trio">
        {PLAYBOOK_RULES.map((p) => (
          <Panel key={p.id} title={p.name} className="playbook">
            <PlaybookSketch id={p.id} />
            <p>{p.looksFor}</p>
            <p><b>Stop:</b> {p.stop}</p>
            <dl className="playbook-record" aria-label={`${p.name}, the last 90 days`}>
              <Record name="On paper, 90 days" trades={paper.data} playbook={p.id} />
              <Record name="Live, 90 days" trades={live.data} playbook={p.id} />
            </dl>
          </Panel>
        ))}
      </div>

      <div className="cols">
        <Panel title="Before every trade" note="Each step can end it, and the desk writes down which one did.">
          <ol className="step-list">
            {STEPS.map((s) => <li key={s.name}><b>{s.name}</b><p>{s.what}</p></li>)}
          </ol>
        </Panel>
        <Panel title="What they trade under" className="playbook-rules">
          {values.error && <ErrorNotice message={`The settings are not loading: ${values.error}`} onRetry={() => void values.refresh()} />}
          {!values.data && !values.error && <Empty role="status">Loading…</Empty>}
          <Pairs label="Settings">
            {settings.map((v) => <Pair key={v.key} name={v.label}>{settingWords(v)}</Pair>)}
          </Pairs>
          <Link className="more-link" href={settingsHref('trading-desk')}>Change these in Settings</Link>
          {ownLimits.length > 0 && (
            <>
              <h3>{needsSecondPerson(values.data?.values) ? 'Money limits, which two people change' : 'Money limits'}</h3>
              <Pairs label="Money limits">
                {ownLimits.map((l) => <Pair key={l.name} name={l.label}>{valueWords(l.effective, l.unit)}</Pair>)}
              </Pairs>
              <Link className="more-link" href={settingsHref('risk-limits')}>Change these in Risk limits</Link>
            </>
          )}
        </Panel>
      </div>
      <MoneyFitsPanel />
    </div>
  )
}

function Record({ name, trades, playbook }: { name: string; trades: OrchestratorTrade[] | null; playbook: string }) {
  const sum = totals((trades ?? []).filter((t) => t.playbook === playbook))
  return (
    <div>
      <dt>{name}</dt>
      <dd>
        {!trades ? '…' : sum.trades === 0 ? <span>None closed</span> : (
          <>
            <b className={tone(sum.net)}>{profit(sum.net)}</b>
            <span>{sum.won} of {sum.trades} won{sum.avgR !== null && `, ${results(sum.avgR)} on average`}</span>
          </>
        )}
      </dd>
    </div>
  )
}
