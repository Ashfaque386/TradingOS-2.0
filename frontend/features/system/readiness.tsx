'use client'

import Link from 'next/link'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { getFirstSessionReadiness } from '@/lib/api'
import { can } from '@/lib/permissions'
import { placeOf } from '@/lib/settings-view'
import { useQuery } from '@/lib/use-query'

/** Before the first session with real accounts (docs/runbooks/first-session.md): each thing the app can
 * check for itself, whether it holds now, and where to put it right. What is missing comes first. */
export function Readiness() {
  const { role } = useAuth()
  const allowed = can(role, 'GET /api/v1/system/first-session-readiness')
  const { data, error, refresh } = useQuery('first-session-readiness', getFirstSessionReadiness, { enabled: allowed, intervalMs: 60_000 })
  if (!allowed) return null
  const checks = data ? [...data.checks.filter((c) => !c.ok), ...data.checks.filter((c) => c.ok)] : []

  return (
    <Panel
      title="Before the first live session"
      note={data && <span data-testid="readiness-summary">{data.ready ? 'Every check passes.' : `${checks.filter((c) => c.ok).length} of ${checks.length} checks pass.`}</span>}
    >
      {error && <ErrorNotice message={`Could not check: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <Empty role="status">Checking…</Empty>}
      {data && (
        <ScrollBox label="Checks before the first live session" tall>
          <ul className="state-list checks-list" data-testid="readiness-card">
            {checks.map((c) => {
              const place = placeOf(c.where)
              return (
                <li key={c.key} data-light={c.ok ? 'green' : 'amber'} data-testid={`readiness-${c.key}`} data-ok={c.ok}>
                  <b>{c.label}</b>
                  <span>
                    {c.detail}
                    {!c.ok && place && <Link href={place.href}>Put it right in {place.label}</Link>}
                    {!c.ok && !place && <small>Where: {c.where}</small>}
                  </span>
                </li>
              )
            })}
          </ul>
        </ScrollBox>
      )}
    </Panel>
  )
}
