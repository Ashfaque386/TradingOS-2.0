'use client'

import Link from 'next/link'
import { useAuth } from '@/components/shell/auth-provider'
import { Panel } from '@/components/ui/panel'
import { type ReadinessCheck, getFirstSessionReadiness } from '@/lib/api'
import { onlyYou } from '@/lib/go-live'
import { can } from '@/lib/permissions'
import { settingsHref } from '@/lib/settings-view'
import { useQuery } from '@/lib/use-query'

/** What no program can do for the person running the desk, before real money and then each morning. The first
 * is on the broker's side, where the app cannot look; the others it reads from the checks beside it. */
export function OnlyYou() {
  const { role } = useAuth()
  const allowed = can(role, 'GET /api/v1/system/first-session-readiness')
  const { data } = useQuery('first-session-readiness', getFirstSessionReadiness, { enabled: allowed, intervalMs: 60_000 })
  const checks: ReadinessCheck[] | null = data ? data.checks : null

  return (
    <Panel title="Only you can do these">
      <ul className="state-list" data-testid="only-you">
        {onlyYou(checks).map((item) => (
          <li key={item.key} data-light={item.done === null ? undefined : item.done ? 'green' : 'amber'} data-testid={`only-you-${item.key}`}>
            <b>{item.label}</b>
            <span>
              {item.detail}
              {item.settings && item.done === false && <Link href={settingsHref(item.settings)}>{item.linkText}</Link>}
            </span>
          </li>
        ))}
      </ul>
    </Panel>
  )
}
