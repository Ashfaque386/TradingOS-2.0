'use client'

import Link from 'next/link'
import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Meter } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel } from '@/components/ui/panel'
import { getGoLive, requestGoLiveSignOff } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { plainly } from '@/lib/format'
import { goLiveAnswer, goLiveRows } from '@/lib/go-live'
import { can } from '@/lib/permissions'
import { settingsHref } from '@/lib/settings-view'
import { usePolling } from '@/lib/use-polling'
import { OnlyYou } from './only-you'
import { Readiness } from './readiness'
import { SignOffs } from './sign-offs'

/** Whether the desk may trade real money yet, what is still missing, and the sign-off: a second person's,
 * unless an administrator has turned that off in Settings > Security. "Trade on" is set to live in Settings; the server refuses it until this page says it may. */
export function GoLiveView() {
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
      setError(messageOf(err, 'Could not ask for the sign-off. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="view">
      <PageHeader title="Go live">
        The desk trades on paper until its own record is good enough, and then only once {data?.second_person === false ? 'the sign-off is approved' : 'a second person agrees'}. <Link href={settingsHref('trading-desk')}>Trade on</Link> is where it is switched.
      </PageHeader>
      {state.error && <ErrorNotice message={`Could not read where the desk stands: ${state.error}`} onRetry={() => void state.refresh()} />}

      <div className="cols">
        <div className="stack">
          <Panel title="Can the desk trade real money?">
            {!data && !state.error && <Empty role="status">Loading…</Empty>}
            {data && (
              <>
                <p className="answer" aria-live="polite"><b className={data.live_allowed ? 'up' : 'warn'}>{data.live_allowed ? 'Yes.' : 'Not yet.'}</b> {goLiveAnswer(data)}</p>
                <ul className="gate">
                  {goLiveRows(data).map((row) => (
                    <li key={row.label} data-pass={row.pass}>
                      <div><b>{row.label}</b><span className={row.pass ? 'up' : ''}>{row.pass ? 'Done' : 'Not yet'}</span></div>
                      {row.share !== null && <Meter share={row.share} tone={row.pass ? 'up' : ''} />}
                      <small>{row.value}</small>
                    </li>
                  ))}
                </ul>
                {data.notes.map((n) => <p key={n} className="note">{plainly(n)}</p>)}
                {mayAsk && (
                  <div className="panel-actions">
                    <button type="button" className="btn btn-primary" disabled={!data.eligible || !data.capital_set || pending || busy} onClick={() => void ask()}>
                      {pending ? 'Sign-off asked for' : 'Ask for the go-live sign-off'}
                    </button>
                    {!data.eligible && <span className="note">It can be asked for once all four are done.</span>}
                    {data.eligible && !data.capital_set && <span className="note">It can be asked for once the live starting capital is set.</span>}
                  </div>
                )}
                {error && <ErrorNotice message={error} />}
              </>
            )}
          </Panel>
          <SignOffs secondPerson={data?.second_person !== false} onDecided={() => void state.refresh()} />
        </div>
        <div className="stack">
          <OnlyYou />
          <Readiness />
        </div>
      </div>
    </div>
  )
}
