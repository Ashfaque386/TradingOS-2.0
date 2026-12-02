'use client'

import { useState } from 'react'
import { Archive } from 'lucide-react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ApiError, deprecateStrategy } from '@/lib/api'

export const DEPRECATE_PHRASE = 'deprecate'

/** The last lifecycle step: retire a strategy nobody should trade. The server refuses while any of
 * its paper or live subscriptions is on (it names them), so they are switched off on the Paper Desk
 * or the live panel first, where an open position is dealt with deliberately. */
export function DeprecatePanel({
  strategyId,
  strategyName,
  onDone,
}: {
  strategyId: string
  strategyName: string
  onDone: () => void
}) {
  const [open, setOpen] = useState(false)
  return (
    <section className="mt-6 rounded-lg border border-slate-500/30 p-4" aria-labelledby="retire-heading">
      <h3 id="retire-heading" className="flex items-center gap-2 text-sm font-semibold text-white">
        <Archive className="size-4" />Retire this strategy
      </h3>
      <p className="mt-1 text-xs text-slate-400">
        Moves it to Deprecated. It stops showing as in flight, and it cannot be traded again: no new paper
        subscription, no switching an old one back on, no live intents. Its versions, backtests, fills and
        audit history stay. Switch off its paper and live subscriptions first. This cannot be undone.
      </p>
      <button type="button" className="button-secondary mt-3" onClick={() => setOpen(true)}>
        Deprecate…
      </button>
      {open && (
        <ConfirmDialog
          title={`Deprecate ${strategyName}`}
          description="Recorded in the audit log with your reason. A strategy worth trading again later is created anew."
          confirmLabel="Deprecate"
          busyLabel="Deprecating…"
          tone="danger"
          phrase={DEPRECATE_PHRASE}
          reason={{ label: 'Reason', hint: 'Why it is retired, for whoever reads the audit log later.' }}
          onConfirm={async (reason) => {
            try {
              await deprecateStrategy(strategyId, reason)
            } catch (err) {
              throw new Error(err instanceof ApiError ? err.message : 'Could not deprecate this strategy.')
            }
            onDone()
          }}
          onClose={() => setOpen(false)}
        />
      )}
    </section>
  )
}
