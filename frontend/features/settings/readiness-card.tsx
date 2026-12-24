'use client'

import { CheckCircle2, CircleDashed } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { getFirstSessionReadiness } from '@/lib/api'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

// Before the first live session (docs/runbooks/first-session.md): each thing the app can check for itself,
// whether it holds now, and where to put it right. The session itself (real accounts, market hours) is the
// operator's; this is the list to clear first.

export function ReadinessCard() {
  const { role } = useAuth()
  const allowed = can(role, 'GET /api/v1/system/first-session-readiness')
  const { data, error, refresh } = useQuery('first-session-readiness', getFirstSessionReadiness, {
    enabled: allowed,
    intervalMs: 60_000,
  })
  if (!allowed) return null
  const passing = data ? data.checks.filter((c) => c.ok).length : 0

  return (
    <div className="set-block" aria-label="Before the first live session" data-testid="readiness-card">
      <div className="set-block-head">
        <div>
          <h2>Before the first live session</h2>
          <p>What the app can check for itself before a session with real accounts. The session follows docs/runbooks/first-session.md.</p>
        </div>
      </div>
      {error && <ErrorNotice message={`Could not check: ${error}`} onRetry={() => void refresh()} />}
      {data && (
        <>
          <p className={data.ready ? 'set-inbound-ok mb-2' : 'set-inbound-note mb-2'} data-testid="readiness-summary">
            {data.ready ? 'Every check passes.' : `${passing} of ${data.checks.length} checks pass.`}
          </p>
          <ul className="space-y-2">
            {data.checks.map((c) => (
              <li key={c.key} className="flex items-start gap-2 text-xs" data-testid={`readiness-${c.key}`} data-ok={c.ok}>
                {c.ok ? (
                  <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-emerald-400" aria-label="passes" />
                ) : (
                  <CircleDashed className="mt-0.5 size-3.5 shrink-0 text-amber-400" aria-label="not yet" />
                )}
                <div>
                  <strong>{c.label}</strong>
                  <p className="text-muted-foreground">
                    {c.detail}
                    {!c.ok && <> Where: {c.where}.</>}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}
