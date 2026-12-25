'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { ProfitChart } from '@/features/trades/profit-chart'
import { type PlaybookBacktest, getRecordedDays, listPlaybookBacktests, startPlaybookBacktest } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { dayMonth, daySpan, many, momentShort, profit, results, tone } from '@/lib/format'
import { can } from '@/lib/permissions'
import { PLAYBOOK_IDS, curvePoints, settingsWords, verdict } from '@/lib/playbook-backtests'
import { EXIT_WORDS, PLAYBOOK_LABEL, PLAYBOOK_SHORT } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'

const nameOf = (names: Record<string, string>, id: string) => names[id] ?? id

// Backtests of the orchestrator's playbooks: recorded sessions replayed through its own trade
// pipeline (the same steps as a live day), with the playbooks and settings chosen here. Nothing is
// traded and no setting changes.
export function BacktestsView() {
  const { role } = useAuth()
  const mayRun = can(role, 'POST /api/v1/research/backtests')
  const list = usePolling(listPlaybookBacktests, { intervalMs: 15_000 })
  const [picked, setPicked] = useState<string | null>(null)
  const rows = list.data ?? []
  const shown = rows.find((b) => b.id === picked) ?? rows[0]

  return (
    <div className="view">
      <PageHeader title="Backtests">The playbooks replayed over recorded days, through the same steps as a live one: exit plan, odds, size, risk budget, and fills with India&apos;s costs. Nothing is traded and no setting changes.</PageHeader>
      {list.error && <ErrorNotice message={`The backtests are not loading: ${list.error}`} onRetry={() => void list.refresh()} />}
      <div className="cols">
        <div className="stack">
          {shown ? <Result key={shown.id} bt={shown} /> : !list.error && (
            <Panel title="The result"><Empty role="status">{list.data ? `No backtest yet.${mayRun ? ' Choose the days and the playbooks, and run one.' : ''}` : 'Loading…'}</Empty></Panel>
          )}
        </div>
        <div className="stack">
          {mayRun && <NewBacktest onStarted={async (id) => { setPicked(id); await list.refresh() }} />}
          {rows.length > 0 && (
            <Panel title="Every backtest" note={rows.length > 1 ? 'Pick one to see its result.' : undefined}>
              <ScrollBox label="Every backtest">
                <ul className="pick-list">
                  {rows.map((b) => (
                    <li key={b.id}>
                      <button type="button" aria-pressed={b.id === shown?.id} onClick={() => setPicked(b.id)}>
                        <b>{daySpan(b.params.first_day, b.params.last_day)}</b>
                        <span>{verdict(b)}</span>
                        <small>With {settingsWords(b)}. Run {momentShort(b.started_at)}.</small>
                      </button>
                    </li>
                  ))}
                </ul>
              </ScrollBox>
            </Panel>
          )}
        </div>
      </div>
    </div>
  )
}

function NewBacktest({ onStarted }: { onStarted: (id: string) => Promise<void> }) {
  const days = usePolling(getRecordedDays, { intervalMs: 600_000 })
  const recorded = (days.data ?? []).map((d) => d.day).sort()
  const [first, setFirst] = useState('')
  const [last, setLast] = useState('')
  const [playbooks, setPlaybooks] = useState<string[]>([...PLAYBOOK_IDS])
  const [instrument, setInstrument] = useState('')
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const from = first || recorded[Math.max(0, recorded.length - 20)] || ''
  const to = last || recorded[recorded.length - 1] || ''

  async function run(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const settings: Record<string, number | string> = {}
      if (instrument) settings.instrument = instrument
      if (target) settings.target_r = Number(target)
      const started = await startPlaybookBacktest({ first_day: from, last_day: to, playbooks, settings })
      await onStarted(started.id)
    } catch (err) {
      setError(messageOf(err, 'Could not start the backtest.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="A new backtest" note={days.data ? `${many(recorded.length, 'recorded day')} kept. At most 60 are played, about a minute each.` : undefined}>
      {days.error && <ErrorNotice message={`The recorded days are not loading: ${days.error}`} onRetry={() => void days.refresh()} />}
      <form className="backtest-form" onSubmit={(event) => void run(event)}>
        <div className="field-pair">
          <label>From <input type="date" className="field-box" value={from} min={recorded[0]} max={to} onChange={(e) => setFirst(e.target.value)} /></label>
          <label>To <input type="date" className="field-box" value={to} min={from} max={recorded[recorded.length - 1]} onChange={(e) => setLast(e.target.value)} /></label>
          <label>Traded with
            <select className="field-box" value={instrument} onChange={(e) => setInstrument(e.target.value)}>
              <option value="">The current setting</option><option value="cash">Cash</option><option value="futures">Futures</option><option value="options">Options</option>
            </select>
          </label>
          <label>Target, in R <input type="number" className="field-box" min={1} max={5} step={0.25} placeholder="The current one" value={target} onChange={(e) => setTarget(e.target.value)} /></label>
        </div>
        <fieldset>
          <legend>Playbooks</legend>
          {PLAYBOOK_IDS.map((p) => (
            <label key={p}>
              <input type="checkbox" checked={playbooks.includes(p)} onChange={(e) => setPlaybooks(e.target.checked ? [...playbooks, p] : playbooks.filter((x) => x !== p))} />
              {PLAYBOOK_LABEL[p]}
            </label>
          ))}
        </fieldset>
        <button type="submit" className="btn btn-primary" disabled={busy || playbooks.length === 0 || !from || !to}>{busy ? 'Starting…' : 'Run the backtest'}</button>
        {error && <ErrorNotice message={error} />}
      </form>
    </Panel>
  )
}

function Result({ bt }: { bt: PlaybookBacktest }) {
  const trades = bt.results.trades ?? []
  const s = bt.results.score
  const title = daySpan(bt.params.first_day, bt.params.last_day)
  const note = `${bt.days ? `${many(bt.days, 'day')}, with` : 'With'} ${settingsWords(bt)}.${bt.results.modelled ? ' Futures and options in it are priced by a model: past days kept no prices for them.' : ''}`
  if (bt.status !== 'done' || !s || s.trades === 0) {
    return <Panel title={title} note={note}>{bt.status === 'failed' ? <ErrorNotice message={verdict(bt)} /> : <Empty role="status">{verdict(bt)}</Empty>}</Panel>
  }
  return (
    <>
      <Panel title={title} note={note} className="study">
        <Stats label="The backtest’s totals">
          <Stat lead label="after costs" tone={tone(s.net)}>{profit(s.net)}</Stat>
          <Stat label={s.trades === 1 ? 'trade' : 'trades'}>{s.trades}</Stat>
          <Stat label={`won (${s.won} of ${s.trades})`}>{Math.round((s.won / s.trades) * 100)}%</Stat>
          <Stat label="a trade" tone={tone(s.avg_r)}>{results(s.avg_r)}</Stat>
        </Stats>
        <ProfitChart points={curvePoints(bt)} />
      </Panel>
      <Panel title="By playbook">
        <div className="table-wrap" role="region" aria-label="By playbook, scrolls sideways" tabIndex={0}>
          <table className="data-table">
            <thead><tr><th scope="col">Playbook</th><th scope="col" className="num">Trades</th><th scope="col" className="num">Won</th><th scope="col" className="num wide-only">Average</th><th scope="col" className="num">After costs</th></tr></thead>
            <tbody>
              {Object.entries(bt.results.by_playbook ?? {}).map(([p, x]) => (
                <tr key={p}><th scope="row">{nameOf(PLAYBOOK_LABEL, p)}</th><td className="num">{x.trades}</td><td className="num">{x.won}</td><td className={`num wide-only ${tone(x.avg_r)}`}>{results(x.avg_r)}</td><td className={`num ${tone(x.net)}`}>{profit(x.net)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      {trades.length > 0 && (
        <Panel title="Every trade">
          <ScrollBox label="Every trade of the backtest" tall>
            <table className="data-table trade-table">
              <thead><tr><th scope="col">Day</th><th scope="col">Stock</th><th scope="col" className="wide-only">Playbook</th><th scope="col" className="wide-only">How it ended</th><th scope="col" className="num">Result</th><th scope="col" className="num">Profit</th></tr></thead>
              <tbody>
                {trades.map((t, i) => (
                  <tr key={i}>
                    <td>{dayMonth(t.day)}</td>
                    <th scope="row">{t.symbol} <span className={`tag tag-small ${t.side === 'buy' ? 'tag-up' : 'tag-down'}`}>{t.side === 'buy' ? 'Long' : 'Short'}</span></th>
                    <td className="wide-only">{nameOf(PLAYBOOK_SHORT, t.playbook)}</td>
                    <td className="wide-only cap">{t.exit ? nameOf(EXIT_WORDS, t.exit) : '—'}</td>
                    <td className="num">{results(t.r)}</td>
                    <td className={`num ${tone(t.net)}`}><b>{profit(t.net)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        </Panel>
      )}
    </>
  )
}
