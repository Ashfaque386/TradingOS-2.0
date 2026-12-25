'use client'

import { useState } from 'react'
import { Download } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Panel } from '@/components/ui/panel'
import { type BrokerComparison, ApiError, compareBrokerCloses, downloadBrokerRecording, getBrokerRecordings } from '@/lib/api'
import { comparisonSummary, recordingsSummary } from '@/lib/broker-check'
import { dayShort, momentShort } from '@/lib/format'
import { useQuery } from '@/lib/use-query'

// Two checks. Upstox's quote answer is recorded by the app itself (with the market open and after the
// close) so the field carrying the exchange's own timestamp can be settled; and Zerodha's and Upstox's daily
// closes for a symbol are compared, finding the days the ratio between them steps (a corporate-action
// adjustment one broker made differently).

export function BrokerCheck() {
  const recordings = useQuery('broker-recordings', getBrokerRecordings)
  const [symbol, setSymbol] = useState('INFY')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<BrokerComparison | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function compare() {
    setBusy(true)
    setError(null)
    try {
      setResult(await compareBrokerCloses(symbol.trim().toUpperCase()))
    } catch (err) {
      setResult(null)
      setError(err instanceof ApiError ? err.message : 'The comparison could not be made.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="stack" data-testid="broker-check-tab">
      <Panel title="Zerodha and Upstox, close by close" note="Both brokers’ daily closes for the last 400 days up to yesterday. Needs both connected with today’s sign-in.">
        <form
          className="fields"
          onSubmit={(e) => {
            e.preventDefault()
            void compare()
          }}
        >
          <label>
            Symbol
            <input className="field-box" value={symbol} maxLength={32} onChange={(e) => setSymbol(e.target.value)} />
          </label>
          <button className="btn btn-primary" type="submit" disabled={busy || symbol.trim() === ''}>{busy ? 'Comparing…' : 'Compare'}</button>
        </form>
        {error && <p className="note down" role="alert">{error}</p>}
        {result && (
          <div data-testid="comparison-result">
            <p className="note">{comparisonSummary(result)}</p>
            {result.largest.length > 0 && (
              <div className="table-wrap" role="region" aria-label="Largest differences, scrolls sideways" tabIndex={0}>
                <table className="data-table" aria-label="Largest differences">
                  <thead>
                    <tr><th scope="col">Day</th><th scope="col" className="num">Zerodha</th><th scope="col" className="num">Upstox</th><th scope="col" className="num">Difference</th></tr>
                  </thead>
                  <tbody>
                    {result.largest.map((d) => (
                      <tr key={d.day}>
                        <th scope="row">{dayShort(d.day)}</th>
                        <td className="num">{d.zerodha_close.toFixed(2)}</td>
                        <td className="num">{d.upstox_close.toFixed(2)}</td>
                        <td className="num">{d.difference_pct.toFixed(2)}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </Panel>

      <Panel title="Upstox’s exchange timestamp" note="Upstox’s own quote answers, recorded by the app, so the field that carries the exchange’s time can be settled.">
        {recordings.error && <ErrorNotice message={`Could not list the recordings: ${recordings.error}`} onRetry={() => void recordings.refresh()} />}
        {recordings.data && (
          <>
            <p className="note" data-testid="recordings-summary">{recordingsSummary(recordings.data)}</p>
            {recordings.data.recordings.length > 0 && (
              <ul className="stand-list">
                {recordings.data.recordings.map((r) => (
                  <li key={r.name}>
                    <span>{r.session === 'open' ? 'Market open' : 'After the close'}, {momentShort(r.captured_at)}</span>
                    <button type="button" className="btn btn-small" onClick={() => void downloadBrokerRecording(r.name)}><Download className="size-4" aria-hidden="true" /> {r.name}</button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </Panel>
    </div>
  )
}
