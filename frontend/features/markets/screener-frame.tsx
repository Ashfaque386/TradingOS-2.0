'use client'

import { usePathname } from 'next/navigation'
import { TriangleAlert } from 'lucide-react'
import { PageHeader } from '@/components/ui/page-header'
import { SCREENER_VIEWS, screenerViewFor } from '@/lib/screener-view'

/**
 * What every page of the Screener's figures shares: its title and the analytics-not-advice notice. The
 * notice is part of the frame, not of each page, so none of them can be shown without it.
 */
export function ScreenerFrame({ children }: { children: React.ReactNode }) {
  const view = screenerViewFor(usePathname()) ?? SCREENER_VIEWS[0]

  return (
    <div className="screener-page">
      <PageHeader title={view.label}>{view.summary}</PageHeader>

      <ScreenerDisclaimer />
      {children}
    </div>
  )
}

export function ScreenerDisclaimer() {
  return (
    <aside className="screener-disclaimer" aria-label="Not investment advice">
      <TriangleAlert className="size-4 shrink-0" aria-hidden="true" />
      <p>
        <strong>Analytics, not investment advice.</strong> The Screener describes what prices, volume and
        open interest have already done in the session. It does not predict what they will do, recommend
        buying or selling anything, or place orders. Trading equity derivatives carries a high risk of
        loss.
      </p>
    </aside>
  )
}
