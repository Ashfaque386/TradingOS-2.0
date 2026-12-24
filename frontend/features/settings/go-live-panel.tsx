'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { getGoLive, requestGoLiveSignOff } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { goLiveRows } from '@/lib/go-live'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

// The go-live gate for the orchestrator: "Trade on" may be set to live only when the orchestrator's
// own record passes the gate and another administrator or risk manager has signed it off.
export function GoLivePanel() {
  const { role } = useAuth()
  const mayAsk = can(role, 'POST /api/v1/orchestrator/go-live/sign-off')
  const state = usePolling(getGoLive, { intervalMs: 60_000 })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const data = state.data
  const pending = data?.sign_off?.status === 'pending'

  async function ask() {
    setBusy(true)
    setError(null)
    try {
      await requestGoLiveSignOff()
      await state.refresh()
    } catch (err) {
      setError(messageOf(err, 'Could not ask for the sign-off.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="opv-group go-live" aria-labelledby="go-live-title">
      <h3 id="go-live-title">Go-live gate</h3>
      <p className="set-inbound-note">
        &ldquo;Trade on&rdquo; can be set to live only when the playbooks&apos; own record passes this gate and another administrator or risk manager has signed it off in Mission Control. Run dry runs first: they check every live order against the broker and send nothing.
      </p>
      {state.error && <ErrorNotice message={`Could not read the gate: ${state.error}`} onRetry={() => void state.refresh()} />}
      {data && (
        <>
          <ul className="go-live-checks">
            {goLiveRows(data).map((row) => (
              <li key={row.label} data-pass={row.pass}>
                <span>{row.pass ? 'Passes' : 'Not yet'}</span>
                <strong>{row.label}</strong>
                <small>{row.value}</small>
              </li>
            ))}
          </ul>
          {data.notes.map((n) => <p key={n} className="set-inbound-note">{n}</p>)}
          <p className="go-live-status" aria-live="polite">
            {data.live_allowed
              ? 'Live is allowed: the gate passes and the sign-off is approved.'
              : data.sign_off?.problem
                ? `Live is not allowed yet: ${data.sign_off.problem}.`
                : `Live is not allowed yet: ${data.reasons.join('; ')}.`}
          </p>
          {mayAsk && (
            <button type="button" className="today-button today-button-primary" disabled={!data.eligible || pending || busy} onClick={() => void ask()}>
              {pending ? 'Sign-off asked for' : 'Ask for the go-live sign-off'}
            </button>
          )}
          {error && <ErrorNotice message={error} />}
        </>
      )}
    </section>
  )
}
