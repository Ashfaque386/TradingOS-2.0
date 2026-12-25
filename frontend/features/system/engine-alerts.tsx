'use client'

import Link from 'next/link'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type EngineAlert, listEngineAlerts } from '@/lib/api'
import { alertFacts, splitAlerts } from '@/lib/engine-alerts'
import { many, momentShort, plainly } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

const CLEARED_SHOWN = 10
const LIGHT = { critical: 'red', warning: 'amber', info: 'gray' } as const
const WORDS = { critical: 'Needs you now', warning: 'Needs a look', info: 'To know' } as const

/** What needs a person: the engine's open alerts and the sign-offs that wait, or that nothing does. An
 * alert closes itself when the problem is gone; nothing here dismisses one that is still true. The same
 * alerts go to the channels that take "Engine alerts" in Settings. */
export function NeedsYou({ signOffs }: { signOffs: number }) {
  const { data, error, lastUpdated, refresh } = usePolling(() => listEngineAlerts('all', 60), { intervalMs: 30_000 })
  const { open, cleared } = splitAlerts(data?.alerts ?? [])
  const now = lastUpdated ?? new Date()
  const count = (data?.open_count ?? 0) + signOffs

  return (
    <section id="engine-alerts" className="panel needs-you" aria-label="Engine alerts" data-calm={data && count === 0 ? true : undefined}>
      <header className="panel-head">
        <div>
          <h2>{!data ? 'Checking…' : count === 0 ? 'Nothing needs you' : `${many(count, 'thing')} ${count === 1 ? 'needs' : 'need'} you`}</h2>
          <p>The app checks itself every minute. An alert closes by itself once its problem is gone.</p>
        </div>
      </header>
      {error && <ErrorNotice message={`Could not load the engine alerts: ${error}`} onRetry={() => void refresh()} />}
      {(open.length > 0 || signOffs > 0) && (
        <ul className="state-list alert-list" aria-label="Open engine alerts">
          {open.map((alert) => <Alert key={alert.id} alert={alert} now={now} />)}
          {signOffs > 0 && (
            <li data-light="amber">
              <b>{many(signOffs, 'sign-off')} {signOffs === 1 ? 'waits' : 'wait'} for a decision</b>
              <span><Link href="/system/go-live">Decide in Go live</Link></span>
            </li>
          )}
        </ul>
      )}
      {cleared.length > 0 && (
        <details className="more cleared-alerts">
          <summary>Cleared lately ({cleared.length})</summary>
          <ul className="state-list alert-list" aria-label="Cleared engine alerts">
            {cleared.slice(0, CLEARED_SHOWN).map((alert) => <Alert key={alert.id} alert={alert} now={now} />)}
          </ul>
        </details>
      )}
    </section>
  )
}

function Alert({ alert, now }: { alert: EngineAlert; now: Date }) {
  const cleared = alert.resolved_at !== null
  return (
    <li
      data-light={cleared ? 'green' : LIGHT[alert.severity]}
      role={!cleared && alert.severity === 'critical' ? 'alert' : undefined}
      data-testid="engine-alert"
      data-kind={alert.kind}
      data-state={cleared ? 'cleared' : 'open'}
    >
      <b>{alert.title}{!cleared && <span className="sr-only"> ({WORDS[alert.severity]})</span>}</b>
      <span>
        {alert.detail && plainly(alert.detail)}
        <small><time dateTime={alert.opened_at}>{momentShort(alert.opened_at)}</time>. {alertFacts(alert, now).join(', ')}.</small>
      </span>
    </li>
  )
}
