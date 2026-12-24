'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { ApiError, getTestAlertStatus, sendTestAlert } from '@/lib/api'
import { engineChannelsSummary, testAlertSummary } from '@/lib/engine-alerts'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

/**
 * Who hears engine alerts (a backup that failed or is overdue, a broker refusing the credentials, slow orders,
 * the audit archive failing), and a button that sends a test one through the same path a real alert takes.
 */
export function EngineAlertTest() {
  const { role } = useAuth()
  const canTest = can(role, 'POST /api/v1/engine-alerts/test')
  const { data, error, refresh } = usePolling(getTestAlertStatus, { intervalMs: 60_000 })
  const summary = data ? engineChannelsSummary(data) : null
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)

  async function test() {
    setBusy(true)
    setOutcome(null)
    try {
      const sent = await sendTestAlert()
      setOutcome({ ok: true, text: `Sent to ${sent.channels.length === 1 ? 'one channel' : `${sent.channels.length} channels`}. Check that it arrived.` })
      void refresh()
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The test alert was not sent.' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="set-inbound" aria-label="Engine alerts">
      <label>Engine alerts</label>
      {error && <ErrorNotice message={`Could not read the engine alert channels: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <p className="set-inbound-note">Checking…</p>}
      {summary && (
        <p className={summary.tone === 'ok' ? 'set-inbound-ok' : 'set-inbound-error'} data-testid="engine-alert-channels" data-tone={summary.tone}>
          {summary.text}
        </p>
      )}
      <p className="set-inbound-note">
        The app tells these channels when it needs a person: a backup failed or is overdue, a broker refuses the stored
        credentials, orders are slow to reach the broker, or the audit archive fails. If the whole app is down it cannot
        send anything, so check the Today screen if alerts go quiet.
      </p>
      {data && (
        <div className="flex flex-wrap items-center gap-3">
          {canTest && (
            <button className="set-btn set-btn-secondary" disabled={busy || data.engine_channels.length === 0} onClick={() => void test()}>
              {busy ? 'Sending…' : 'Send a test alert'}
            </button>
          )}
          <span className="set-inbound-note" data-testid="engine-alert-test">{testAlertSummary(data)}</span>
        </div>
      )}
      {outcome && (
        <p className={outcome.ok ? 'set-inbound-ok' : 'set-inbound-error'} role="status">
          {outcome.text}
        </p>
      )}
    </div>
  )
}
