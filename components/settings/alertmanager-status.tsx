'use client'

import { useState } from 'react'
import { useAuth } from '@/components/auth/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { ApiError, getAlertmanagerStatus, sendTestAlert } from '@/lib/api'
import { alertmanagerSummary, directDeliverySummary, testAlertSummary } from '@/lib/engine-alerts'
import { can } from '@/lib/permissions'
import { indiaStamp } from '@/lib/time'
import { usePolling } from '@/lib/use-polling'

/**
 * Whether the alerts Prometheus raises can reach the channels above: is Alertmanager up, has the webhook
 * token been created, when did an alert last come through it, and which channels hear straight from
 * Alertmanager when the backend itself is down. An administrator can send a test alert that makes the whole
 * round trip and clears itself a minute later.
 */
export function AlertmanagerStatus() {
  const { role } = useAuth()
  const canTest = can(role, 'POST /api/v1/engine-alerts/alertmanager/test')
  const { data, error, refresh } = usePolling(getAlertmanagerStatus, { intervalMs: 60_000 })
  const summary = data ? alertmanagerSummary(data) : null
  const direct = data ? directDeliverySummary(data) : null
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)

  async function test() {
    setBusy(true)
    setOutcome(null)
    try {
      const sent = await sendTestAlert()
      setOutcome({
        ok: true,
        text: `Sent. Each channel taking engine alerts hears it, and that it cleared after ${indiaStamp(sent.resolves_at)} IST.`,
      })
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'The test alert was not sent.' })
    } finally {
      setBusy(false)
    }
  }

  const tone = (t: 'ok' | 'warn' | 'off') => (t === 'ok' ? 'set-inbound-ok' : t === 'warn' ? 'set-inbound-error' : 'set-inbound-note')

  return (
    <div className="set-inbound" aria-label="Prometheus alerts">
      <label>Prometheus alerts</label>
      {error && <ErrorNotice message={`Could not check Alertmanager: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <p className="set-inbound-note">Checking…</p>}
      {summary && (
        <p className={tone(summary.tone)} data-testid="alertmanager-status" data-tone={summary.tone}>
          {summary.text}
        </p>
      )}
      {direct && (
        <p className={tone(direct.tone)} data-testid="alertmanager-direct" data-tone={direct.tone}>
          {direct.text}
        </p>
      )}
      <p className="set-inbound-note">
        What Prometheus raises (a stalled price feed, a slow order, the alert watcher stopping) goes to the channels
        subscribed to “Engine alerts”. An alert that the backend is down cannot go through the backend, so Alertmanager
        sends that one to those channels itself.
      </p>
      {data?.configured && (
        <div className="flex flex-wrap items-center gap-3">
          {canTest && (
            <button className="set-btn set-btn-secondary" disabled={busy} onClick={() => void test()}>
              {busy ? 'Sending…' : 'Send a test alert'}
            </button>
          )}
          <span className="set-inbound-note" data-testid="alertmanager-test">{testAlertSummary(data)}</span>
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
