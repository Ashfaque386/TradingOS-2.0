'use client'

import { useState } from 'react'
import { Download } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type BrokerComparison, ApiError, compareBrokerCloses, downloadBrokerRecording, getBrokerRecordings } from '@/lib/api'
import { comparisonSummary, recordingsSummary } from '@/lib/broker-check'
import { indiaStamp } from '@/lib/time'
import { useQuery } from '@/lib/use-query'

// Gap G17's two checks. Upstox's quote answer is recorded by the app itself (with the market open and after the
// close) so the field carrying the exchange's own timestamp can be settled; and Zerodha's and Upstox's daily
// closes for a symbol are compared, finding the days the ratio between them steps (a corporate-action
// adjustment one broker made differently).

export function BrokerCheckTab() {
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
    <div className="space-y-6" data-testid="broker-check-tab">
      <section aria-label="Upstox quote recordings">
        <h3 className="mb-1 text-sm font-semibold">Upstox&apos;s exchange timestamp</h3>
        {recordings.error && <ErrorNotice message={`Could not list the recordings: ${recordings.error}`} onRetry={() => void recordings.refresh()} />}
        {recordings.data && (
          <>
            <p className="set-inbound-note mb-2" data-testid="recordings-summary">{recordingsSummary(recordings.data)}</p>
            {recordings.data.recordings.length > 0 && (
              <ul className="space-y-1 text-xs">
                {recordings.data.recordings.map((r) => (
                  <li key={r.name} className="flex items-center gap-3">
                    <span className="mono">{r.session === 'open' ? 'Market open' : 'After the close'}</span>
                    <span>{indiaStamp(r.captured_at)} IST</span>
                    <button className="set-btn set-btn-ghost" onClick={() => void downloadBrokerRecording(r.name)}>
                      <Download className="size-3.5" /> {r.name}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>

      <section aria-label="Zerodha and Upstox compared">
        <h3 className="mb-1 text-sm font-semibold">Zerodha and Upstox, close by close</h3>
        <p className="set-inbound-note mb-2">
          Both brokers&apos; daily closes for the last 400 days up to yesterday. Needs both connected with today&apos;s token.
        </p>
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            void compare()
          }}
        >
          <label className="set-field">
            Symbol
            <input value={symbol} maxLength={32} onChange={(e) => setSymbol(e.target.value)} />
          </label>
          <button className="set-btn set-btn-primary" type="submit" disabled={busy || symbol.trim() === ''}>
            {busy ? 'Comparing…' : 'Compare'}
          </button>
        </form>
        {error && <p className="opv-hint opv-hint-bad mt-2" role="alert">{error}</p>}
        {result && (
          <div className="mt-3" data-testid="comparison-result">
            <p className="text-xs">{comparisonSummary(result)}</p>
            {result.largest.length > 0 && (
              <div className="set-matrix table-scroll mt-2">
                <table aria-label="Largest differences">
                  <thead>
                    <tr><th>Day</th><th>Zerodha</th><th>Upstox</th><th>Difference</th></tr>
                  </thead>
                  <tbody>
                    {result.largest.map((d) => (
                      <tr key={d.day}>
                        <td className="mono">{d.day}</td>
                        <td className="mono">{d.zerodha_close.toFixed(2)}</td>
                        <td className="mono">{d.upstox_close.toFixed(2)}</td>
                        <td className="mono">{d.difference_pct.toFixed(2)}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  )
}
