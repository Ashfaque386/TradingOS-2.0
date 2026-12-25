'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats, Swing } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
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
import { daySpan, many, momentShort, plainly, profit, results, tone } from '@/lib/format'
import { can } from '@/lib/permissions'
import { FEW_TRADES, costWords, rankedVariants, settingName, settingValue, studyHeadline, studyReason, variantWords } from '@/lib/research'
import { usePolling } from '@/lib/use-polling'

// The off-day research: what each study came to, everything it tried, how that held up on days it never
// saw, and the changes it proposes. A proposal changes nothing until a person approves it.
export function ResearchView() {
  const { role } = useAuth()
  const mayStart = can(role, 'POST /api/v1/research/studies')
  const mayDecide = can(role, 'POST /api/v1/research/proposals/{proposal_id}/approve')
  const studies = usePolling(getResearchStudies, { intervalMs: 15_000 })
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)

  const list = studies.data ?? []
  const running = list.find((s) => s.status === 'running')
  const latest = list.find((s) => s.status !== 'running') ?? list[0]
  const shown = list.find((s) => s.id === picked) ?? latest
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
    }
  }

  return (
    <div className="view">
      <PageHeader
        title="Research"
        actions={mayStart && (
          <button type="button" className="btn" disabled={busy !== null || Boolean(running)} onClick={() => void act('start', () => startResearchStudy(30), 'Could not start a study.')}>
            {running ? 'A study is running…' : 'Run a study now'}
          </button>
        )}
      >
        The playbooks played again over the last 30 recorded days, as they are set and with one setting changed at a time. It runs every evening. Nothing changes until you approve it.
      </PageHeader>
      {error && <ErrorNotice message={error} />}
      {studies.error && <ErrorNotice message={`The studies are not loading: ${studies.error}`} onRetry={() => void studies.refresh()} />}

      {pending.length > 0 && (
        <Panel title="Waiting for you" className="panel-asks" note="Each did better than the current settings on days it never saw.">
          <ul className="proposals">
            {pending.map((p) => <Proposal key={p.id} proposal={p} mayDecide={mayDecide} busy={busy !== null} act={act} />)}
          </ul>
        </Panel>
      )}
      {running && running.id !== shown?.id && <p className="note" role="status">A study started {momentShort(running.started_at)} is running. It takes about a minute for each day studied.</p>}

      {!studies.data ? (
        !studies.error && <Empty role="status">Loading…</Empty>
      ) : !shown ? (
        <Panel title="No study yet"><Empty>No study yet. The first runs on its own tonight after 7 PM{mayStart ? ', or now with “Run a study now”' : ''}.</Empty></Panel>
      ) : (
        <Study key={shown.id} study={shown} latest={shown.id === latest?.id} onLatest={() => setPicked(null)} />
      )}

      {list.length > 1 && (
        <Panel title="Every study" note="Pick one to read it above.">
          <ScrollBox label="Every study">
            <table className="data-table study-table">
              <thead><tr><th scope="col">Started</th><th scope="col" className="num">Days</th><th scope="col">What it came to</th></tr></thead>
              <tbody>
                {list.map((s) => (
                  <tr key={s.id} className="row-pick" data-picked={s.id === shown?.id || undefined} onClick={() => setPicked(s.id)}>
                    <th scope="row"><button type="button" aria-pressed={s.id === shown?.id} onClick={(e) => { e.stopPropagation(); setPicked(s.id) }}>{momentShort(s.started_at)}</button></th>
                    <td className="num">{s.days || '—'}</td>
                    <td>{s.status === 'failed' ? `Failed: ${s.error}` : s.status === 'running' ? 'Running' : studyHeadline(s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        </Panel>
      )}
    </div>
  )
}

function Proposal({ proposal: p, mayDecide, busy, act }: {
  proposal: ResearchProposal
  mayDecide: boolean
  busy: boolean
  act: (key: string, run: () => Promise<unknown>, failed: string) => Promise<void>
}) {
  const [sure, setSure] = useState(false)
  const name = settingName(p.key)
  return (
    <li>
      <h3>{name}: {settingValue(p.current)} to {settingValue(p.proposed)}</h3>
      <p>{plainly(p.reason)}</p>
      {!mayDecide ? (
        <p className="note">An administrator or a portfolio manager approves or rejects it.</p>
      ) : sure ? (
        <div className="panel-actions" role="group" aria-label="Confirm the change">
          <span>This changes {name} from {settingValue(p.current)} to {settingValue(p.proposed)} now, for the playbooks&apos; next trades.</span>
          <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void act(p.id, () => approveResearchProposal(p.id), 'Could not approve it.').then(() => setSure(false))}>Approve the change</button>
          <button type="button" className="btn" onClick={() => setSure(false)}>Cancel</button>
        </div>
      ) : (
        <div className="panel-actions">
          <button type="button" className="btn btn-primary" disabled={busy} onClick={() => setSure(true)}>Approve…</button>
          <button type="button" className="btn" disabled={busy} onClick={() => void act(p.id, () => rejectResearchProposal(p.id), 'Could not reject it.')}>Reject</button>
        </div>
      )}
    </li>
  )
}

function Study({ study, latest, onLatest }: { study: ResearchStudy; latest: boolean; onLatest: () => void }) {
  if (study.status === 'running') return <Panel title="A study is running"><Empty role="status">It started {momentShort(study.started_at)} and takes about a minute for each day studied.</Empty></Panel>
  if (study.status === 'failed') return <ErrorNotice message={`The study of ${momentShort(study.started_at)} failed: ${study.error}`} />
  const { overall = {}, walk_forward: walk, setups, verdict } = study.results
  const now = overall.current
  const tried = Math.max(0, Object.keys(overall).length - 1)
  return (
    <>
      <Panel
        title={studyHeadline(study)}
        note={`${latest ? 'The latest study' : `The study of ${momentShort(study.started_at)}`}: ${daySpan(study.first_day, study.last_day)}, ${many(study.days, 'day')}${setups ? `, ${many(setups, 'setup')}` : ''}, ${many(tried, 'change')} tried.`}
        actions={!latest && <button type="button" className="btn btn-small" onClick={onLatest}>Back to the latest</button>}
        className="study"
      >
        {verdict && <p>{studyReason(verdict)}</p>}
        {now && (
          <Stats label="The current settings over those days">
            <Stat lead label="a trade, with the current settings" tone={tone(now.avg_r)}>{results(now.avg_r)}</Stat>
            <Stat label="after costs" tone={tone(now.net)}>{profit(now.net)}</Stat>
            <Stat label={`won (${now.won} of ${now.trades})`}>{now.trades ? `${Math.round((now.won / now.trades) * 100)}%` : '—'}</Stat>
          </Stats>
        )}
      </Panel>

      <div className="cols">
        <Variants overall={overall} />
        <div className="stack">
          {now && <WhereItGoes score={now} />}
          {walk && (
            <Panel title="On days it had not seen" note="The change that did best up to a date, judged on the days after it, beside the current settings.">
              <div className="table-wrap" role="region" aria-label="On days it had not seen, scrolls sideways" tabIndex={0}>
                <table className="data-table">
                  <thead><tr><th scope="col">Days judged</th><th scope="col" className="num">Its result</th><th scope="col" className="num">Current</th></tr></thead>
                  <tbody>
                    {walk.steps.map((s) => (
                      <tr key={s.part}>
                        <th scope="row">{daySpan(s.test[0], s.test[1])}<small className="cell-note">{variantWords(s.picked)}</small></th>
                        <Judged score={s.picked_out_of_sample} />
                        <Judged score={s.current_out_of_sample} />
                      </tr>
                    ))}
                    <tr>
                      <th scope="row">All of them</th>
                      <Judged score={walk.picked_out_of_sample} />
                      <Judged score={walk.current_out_of_sample} />
                    </tr>
                  </tbody>
                </table>
              </div>
            </Panel>
          )}
        </div>
      </div>

      {study.report && (
        <details className="panel fold">
          <summary>The study as it was written</summary>
          <div className="study-report">{study.report.split('\n').map((line, i) => <p key={i}>{plainly(line)}</p>)}</div>
        </details>
      )}
    </>
  )
}

function Judged({ score }: { score: ResearchScore }) {
  return <td className={`num ${tone(score.avg_r)}`}><b>{results(score.avg_r)}</b><small className="cell-note">{many(score.trades, 'trade')}</small></td>
}

function Variants({ overall }: { overall: Record<string, ResearchScore> }) {
  const rows = rankedVariants(overall)
  const widest = Math.max(...rows.map((r) => Math.abs(r.score.avg_r ?? 0)), 0.01)
  return (
    <Panel title="Every change tried" note={`Average result of a trade after costs, best first. Under ${FEW_TRADES} trades says little.`}>
      <ScrollBox label="Every change tried" tall>
        <table className="data-table variant-table">
          <thead>
            <tr>
              <th scope="col">Settings</th>
              <th scope="col" className="wide-only" aria-hidden="true" />
              <th scope="col" className="num">Average</th>
              <th scope="col" className="num">Trades</th>
              <th scope="col" className="num wide-only">Won</th>
              <th scope="col" className="num wide-only">Total</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ name, score, current, few }) => (
              <tr key={name} data-current={current || undefined} data-few={(few && !current) || undefined}>
                <th scope="row">{variantWords(name)}</th>
                <td className="wide-only" aria-hidden="true"><Swing value={score.avg_r} widest={widest} /></td>
                <td className={`num ${tone(score.avg_r)}`}><b>{results(score.avg_r)}</b></td>
                <td className="num">{score.trades}</td>
                <td className="num wide-only">{score.won}</td>
                <td className={`num wide-only ${tone(score.net)}`}>{profit(score.net)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollBox>
    </Panel>
  )
}

/** The average trade with the current settings, before its costs, the costs, and what is left. */
function WhereItGoes({ score }: { score: ResearchScore }) {
  const words = costWords(score)
  if (!words) return null
  const cost = -(score.cost_r ?? 0)
  const parts = [
    { name: 'Before costs', value: score.gross_r ?? 0 },
    { name: 'Costs', value: cost },
    { name: 'After costs', value: score.avg_r ?? 0 },
  ]
  const widest = Math.max(...parts.map((p) => Math.abs(p.value)), 0.01)
  return (
    <Panel title="Where the average trade goes" note={words}>
      <ul className="goes">
        {parts.map((p) => (
          <li key={p.name}><span>{p.name}</span><Swing value={p.value} widest={widest} /><b className={tone(p.value)}>{results(p.value)}</b></li>
        ))}
      </ul>
    </Panel>
  )
}
