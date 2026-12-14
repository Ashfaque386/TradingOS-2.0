'use client'

import { useState } from 'react'
import { useAuth } from '@/components/auth/auth-provider'
import { EquityCurve } from '@/components/trades/journal-view'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type PlaybookBacktest, getRecordedDays, listPlaybookBacktests, startPlaybookBacktest } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { can } from '@/lib/permissions'
import { PLAYBOOK_IDS, curvePoints, settingsWords, verdict } from '@/lib/playbook-backtests'
import { PLAYBOOK_LABEL } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'

// Backtests of the orchestrator's playbooks: recorded sessions replayed through its own trade
// pipeline (the same steps as a live day), with the playbooks and settings chosen here. Nothing is
// traded and no setting changes.
export function BacktestsView() {
  const { role } = useAuth()
  const mayRun = can(role, 'POST /api/v1/research/backtests')
  const list = usePolling(listPlaybookBacktests, { intervalMs: 15_000 })
  const days = usePolling(getRecordedDays, { intervalMs: 600_000 })
  const recorded = (days.data ?? []).map((d) => d.day).sort()
  const [first, setFirst] = useState('')
  const [last, setLast] = useState('')
  const [playbooks, setPlaybooks] = useState<string[]>([...PLAYBOOK_IDS])
  const [instrument, setInstrument] = useState('')
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [picked, setPicked] = useState<string | null>(null)

  const rows = list.data ?? []
  const shown = rows.find((b) => b.id === picked) ?? rows[0]
  const from = first || recorded[Math.max(0, recorded.length - 20)] || ''
  const to = last || recorded[recorded.length - 1] || ''

  async function run() {
    setBusy(true)
    setError(null)
    try {
      const settings: Record<string, number | string> = {}
      if (instrument) settings.instrument = instrument
      if (target) settings.target_r = Number(target)
      const started = await startPlaybookBacktest({ first_day: from, last_day: to, playbooks, settings })
      setPicked(started.id)
      await list.refresh()
    } catch (err) {
      setError(messageOf(err, 'Could not start the backtest.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="journal research">
      <header className="journal-head">
        <div>
          <h1>Backtests</h1>
          <p className="today-sub">The playbooks replayed on recorded sessions, through the same steps as a live day: the exit plan, the odds, the size, the day&apos;s risk budget, and a fill with India&apos;s costs. Futures and options on past days are modelled. Nothing is traded.</p>
        </div>
      </header>

      {mayRun && (
        <section aria-labelledby="new-backtest-title" className="backtest-form">
          <h2 id="new-backtest-title">A new backtest</h2>
          <div className="backtest-fields">
            <label>From <input type="date" value={from} min={recorded[0]} max={to} onChange={(e) => setFirst(e.target.value)} /></label>
            <label>To <input type="date" value={to} min={from} max={recorded[recorded.length - 1]} onChange={(e) => setLast(e.target.value)} /></label>
            <label>Traded with
              <select value={instrument} onChange={(e) => setInstrument(e.target.value)}>
                <option value="">The current setting</option><option value="cash">Cash</option><option value="futures">Futures</option><option value="options">Options</option>
              </select>
            </label>
            <label>Target, in R <input type="number" min={1} max={5} step={0.25} placeholder="current" value={target} onChange={(e) => setTarget(e.target.value)} /></label>
          </div>
          <fieldset className="backtest-playbooks">
            <legend>Playbooks</legend>
            {PLAYBOOK_IDS.map((p) => (
              <label key={p}>
                <input type="checkbox" checked={playbooks.includes(p)} onChange={(e) => setPlaybooks(e.target.checked ? [...playbooks, p] : playbooks.filter((x) => x !== p))} />
                {PLAYBOOK_LABEL[p]}
              </label>
            ))}
          </fieldset>
          <p className="today-sub">{recorded.length} recorded days are kept; at most 60 are played, about a minute each.</p>
          <button type="button" className="today-button today-button-primary" disabled={busy || playbooks.length === 0 || !from || !to} onClick={() => void run()}>Run the backtest</button>
          {error && <ErrorNotice message={error} />}
        </section>
      )}

      {list.error && <ErrorNotice message={`The backtests are not loading: ${list.error}`} onRetry={() => void list.refresh()} />}
      {!list.data ? <p className="chatter-empty">Loading…</p> : rows.length === 0 ? (
        <p className="chatter-empty">No backtest yet.{mayRun ? ' Choose the days and playbooks above.' : ''}</p>
      ) : shown && <Result bt={shown} />}

      {rows.length > 1 && (
        <section aria-labelledby="earlier-backtests-title">
          <h2 id="earlier-backtests-title">Earlier backtests</h2>
          <table className="journal-table">
            <thead><tr><th scope="col">Days</th><th scope="col">With</th><th scope="col">Result</th></tr></thead>
            <tbody>
              {rows.map((b) => (
                <tr key={b.id} aria-current={b.id === shown?.id ? 'true' : undefined}>
                  <th scope="row"><button type="button" className="journal-link" onClick={() => setPicked(b.id)}>{b.params.first_day} to {b.params.last_day}</button></th>
                  <td>{settingsWords(b)}</td>
                  <td className="research-verdict">{verdict(b)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  )
}

function Result({ bt }: { bt: PlaybookBacktest }) {
  const trades = bt.results.trades ?? []
  return (
    <section aria-labelledby="backtest-title">
      <h2 id="backtest-title">{bt.params.first_day} to {bt.params.last_day}, {settingsWords(bt)}</h2>
      <p className="go-live-status" aria-live="polite">{verdict(bt)}</p>
      {bt.results.modelled && <p className="today-sub">Futures and options in it are priced by a model: past days kept no derivative prices.</p>}
      {bt.status === 'done' && (
        <div className="journal-grid">
          <section aria-labelledby="bt-curve-title">
            <h3 id="bt-curve-title">Running P&amp;L after costs</h3>
            <EquityCurve points={curvePoints(bt)} />
          </section>
          <section aria-labelledby="bt-playbooks-title">
            <h3 id="bt-playbooks-title">By playbook</h3>
            <table className="journal-table">
              <thead><tr><th scope="col">Playbook</th><th scope="col">Trades</th><th scope="col">Won</th><th scope="col">Average R</th><th scope="col">Net</th></tr></thead>
              <tbody>
                {Object.entries(bt.results.by_playbook ?? {}).map(([p, s]) => (
                  <tr key={p}><th scope="row">{PLAYBOOK_LABEL[p as keyof typeof PLAYBOOK_LABEL] ?? p}</th><td>{s.trades}</td><td>{s.won}</td><td>{s.avg_r === null ? '—' : s.avg_r.toFixed(2)}</td><td>₹{Math.round(s.net).toLocaleString('en-IN')}</td></tr>
                ))}
              </tbody>
            </table>
          </section>
        </div>
      )}
      {trades.length > 0 && (
        <details className="backtest-trades">
          <summary>Every trade ({trades.length})</summary>
          <table className="journal-table">
            <thead><tr><th scope="col">Day</th><th scope="col">Stock</th><th scope="col">Playbook</th><th scope="col">Side</th><th scope="col">Exit</th><th scope="col">R</th><th scope="col">Net</th></tr></thead>
            <tbody>
              {trades.map((t, i) => (
                <tr key={i}><th scope="row">{t.day}</th><td>{t.symbol}</td><td>{PLAYBOOK_LABEL[t.playbook as keyof typeof PLAYBOOK_LABEL] ?? t.playbook}</td><td>{t.side}</td><td>{t.exit ?? '—'}</td><td>{t.r === null ? '—' : t.r.toFixed(2)}</td><td>₹{Math.round(t.net).toLocaleString('en-IN')}</td></tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </section>
  )
}
