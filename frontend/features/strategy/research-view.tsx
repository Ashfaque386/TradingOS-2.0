'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import {
  type ResearchProposal,
  type ResearchScore,
  type ResearchStudy,
  approveResearchProposal,
  getResearchStudies,
  rejectResearchProposal,
  startResearchStudy,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

const SETTING_WORDS: Record<string, string> = {
  orchestrator_target_r: 'Target, in R',
  orchestrator_stop_buffer_atr: 'Stop buffer, in ATR',
  orchestrator_min_edge: 'Minimum edge, in points',
  orchestrator_min_expected_r: 'Least expected R after costs',
  orchestrator_max_cost_r: 'Most costs, in R',
}

/** A setting's value as a person reads it: an unset cost guard is off. */
function shown(v: unknown): string {
  return v === null || v === undefined ? 'off' : String(v)
}

function r(x: number | null | undefined): string {
  return x === null || x === undefined ? '—' : `${x >= 0 ? '+' : ''}${x.toFixed(2)}R`
}

function when(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' }) : '—'
}

function tone(x: number | null | undefined): string {
  return x === null || x === undefined || x === 0 ? '' : x > 0 ? 'up' : 'down'
}

// The off-day research: what each study tried, what it found on days it never saw, and the changes
// it proposes. A proposal changes nothing until a person approves it.
export function ResearchView() {
  const { role } = useAuth()
  const mayStart = can(role, 'POST /api/v1/research/studies')
  const mayDecide = can(role, 'POST /api/v1/research/proposals/{proposal_id}/approve')
  const studies = usePolling(getResearchStudies, { intervalMs: 15_000 })
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<ResearchProposal | null>(null)

  const list = studies.data ?? []
  const latest = list.find((s) => s.status !== 'running' || list.length === 1) ?? list[0]
  const running = list.find((s) => s.status === 'running')
  const pending = list.flatMap((s) => s.proposals).filter((p) => p.status === 'pending')

  async function act(key: string, run: () => Promise<unknown>, failed: string) {
    setBusy(key)
    setError(null)
    try {
      await run()
      await studies.refresh()
    } catch (err) {
      setError(messageOf(err, failed))
    } finally {
      setBusy(null)
      setConfirming(null)
    }
  }

  return (
    <div className="journal research">
      <header className="journal-head">
        <div>
          <h1>Playbook research</h1>
          <p className="today-sub">
            On days without a session, and after 7 PM on those with one, the playbooks are played again on the last 30 recorded days: with the current settings, and with one setting changed at a time. A change is proposed only when it did better on days it never saw. Nothing changes until you approve it.
          </p>
        </div>
        {mayStart && (
          <button type="button" className="today-button today-button-primary" disabled={busy !== null || Boolean(running)} onClick={() => void act('start', () => startResearchStudy(30), 'Could not start a study.')}>
            {running ? 'A study is running…' : 'Run a study now'}
          </button>
        )}
      </header>
      {error && <ErrorNotice message={error} />}
      {studies.error && <ErrorNotice message={`The studies are not loading: ${studies.error}`} onRetry={() => void studies.refresh()} />}

      {pending.length > 0 && (
        <section aria-labelledby="proposals-title">
          <h2 id="proposals-title">Waiting for you</h2>
          <ul className="research-proposals">
            {pending.map((p) => (
              <li key={p.id}>
                <h3>{SETTING_WORDS[p.key] ?? p.key}: {shown(p.current)} → <b>{shown(p.proposed)}</b></h3>
                <p>{p.reason}</p>
                {mayDecide ? (
                  confirming?.id === p.id ? (
                    <div className="research-confirm" role="group" aria-label="Confirm the change">
                      <span>This changes {SETTING_WORDS[p.key] ?? p.key} from {shown(p.current)} to {shown(p.proposed)} now, for the playbooks&apos; next trades.</span>
                      <button type="button" className="today-button today-button-primary" disabled={busy !== null} onClick={() => void act(p.id, () => approveResearchProposal(p.id), 'Could not approve it.')}>Approve the change</button>
                      <button type="button" className="today-button" onClick={() => setConfirming(null)}>Cancel</button>
                    </div>
                  ) : (
                    <div className="research-actions">
                      <button type="button" className="today-button today-button-primary" disabled={busy !== null} onClick={() => setConfirming(p)}>Approve…</button>
                      <button type="button" className="today-button" disabled={busy !== null} onClick={() => void act(p.id, () => rejectResearchProposal(p.id), 'Could not reject it.')}>Reject</button>
                    </div>
                  )
                ) : (
                  <p className="today-sub">An administrator or a portfolio manager approves or rejects it.</p>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {running && running.id !== latest?.id && <p className="chatter-empty">A study started {when(running.started_at)} is running; it takes about a minute a day studied.</p>}

      {!studies.data ? (
        <p className="chatter-empty">Loading…</p>
      ) : !latest ? (
        <p className="chatter-empty">No study yet. The first runs on its own tonight after 7 PM{mayStart ? ', or now with “Run a study now”' : ''}.</p>
      ) : (
        <StudyView study={latest} />
      )}

      {list.length > 1 && (
        <section aria-labelledby="history-title">
          <h2 id="history-title">Earlier studies</h2>
          <table className="journal-table">
            <thead><tr><th scope="col">Started</th><th scope="col">Days</th><th scope="col">Result</th></tr></thead>
            <tbody>
              {list.filter((s) => s.id !== latest?.id).map((s) => (
                <tr key={s.id}>
                  <th scope="row">{when(s.started_at)}</th>
                  <td>{s.days || '—'}</td>
                  <td className="research-verdict">{s.status === 'failed' ? `Failed: ${s.error}` : s.status === 'running' ? 'Running' : (s.results.verdict ?? '')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  )
}

function StudyView({ study }: { study: ResearchStudy }) {
  if (study.status === 'running') return <p className="chatter-empty">The study started {when(study.started_at)} is running; it takes about a minute a day studied.</p>
  if (study.status === 'failed') return <ErrorNotice message={`The study of ${when(study.started_at)} failed: ${study.error}`} />
  const overall = study.results.overall ?? {}
  const wf = study.results.walk_forward
  return (
    <>
      <section aria-labelledby="study-title">
        <h2 id="study-title">Latest study, {study.first_day} to {study.last_day}</h2>
        <div className="journal-reports"><div>{study.report.split('\n').map((line, i) => <p key={i}>{line}</p>)}</div></div>
      </section>
      <div className="journal-grid">
        <section aria-labelledby="variants-title">
          <h2 id="variants-title">Every day studied</h2>
          <ScoreTable rows={Object.entries(overall)} />
        </section>
        {wf && (
          <section aria-labelledby="wf-title">
            <h2 id="wf-title">Walk-forward</h2>
            <p className="today-sub">Each part: the variant with the best average R on the days before it, judged on that part, beside the current settings.</p>
            <table className="journal-table">
              <thead><tr><th scope="col">Days judged</th><th scope="col">Picked</th><th scope="col">Its R</th><th scope="col">Current R</th></tr></thead>
              <tbody>
                {wf.steps.map((s) => (
                  <tr key={s.part}>
                    <th scope="row">{s.test[0].slice(5)} to {s.test[1].slice(5)}</th>
                    <td>{s.picked}</td>
                    <td className={tone(s.picked_out_of_sample.avg_r)}>{r(s.picked_out_of_sample.avg_r)} <small>({s.picked_out_of_sample.trades})</small></td>
                    <td className={tone(s.current_out_of_sample.avg_r)}>{r(s.current_out_of_sample.avg_r)} <small>({s.current_out_of_sample.trades})</small></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}
      </div>
    </>
  )
}

function ScoreTable({ rows }: { rows: [string, ResearchScore][] }) {
  return (
    <table className="journal-table">
      <thead><tr><th scope="col">Settings</th><th scope="col">Trades</th><th scope="col">Won</th><th scope="col">Average R</th><th scope="col">Net</th></tr></thead>
      <tbody>
        {rows.map(([name, s]) => (
          <tr key={name}>
            <th scope="row">{name}</th>
            <td>{s.trades}</td>
            <td>{s.won}</td>
            <td className={tone(s.avg_r)}>{r(s.avg_r)}</td>
            <td className={tone(s.net)}>₹{Math.round(s.net).toLocaleString('en-IN')}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}
