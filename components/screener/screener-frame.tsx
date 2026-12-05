'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { Radar, TriangleAlert } from 'lucide-react'
import { SCREENER_VIEWS, screenerViewFor } from '@/lib/screener-view'

/**
 * The frame every Screener page shares: its title, the section's own navigation, and the
 * analytics-not-advice notice. The notice is part of the frame, not of each page, so no Screener
 * page can be shown without it.
 */
export function ScreenerFrame({ children }: { children: React.ReactNode }) {
  const pathname = usePathname()
  const view = screenerViewFor(pathname) ?? SCREENER_VIEWS[0]

  return (
    <div className="screener-page">
      <header className="screener-header">
        <p className="eyebrow flex items-center gap-2">
          <Radar className="size-3 text-cyan-300" aria-hidden="true" />
          TRADINGOS // SCREENER
        </p>
        <h1>{view.label}</h1>
        <p>{view.summary}</p>
      </header>

      <nav className="screener-views" aria-label="Screener views">
        {SCREENER_VIEWS.map((item) => {
          const active = item.id === view.id
          return (
            <Link
              key={item.id}
              href={item.href}
              className={active ? 'active' : undefined}
              aria-current={active ? 'page' : undefined}
            >
              {item.label}
            </Link>
          )
        })}
      </nav>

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

/** What a view says until the minute screener behind it exists: no made-up rows, no sample prices. */
export function ScreenerNotBuilt({ children }: { children: React.ReactNode }) {
  return (
    <section className="screener-empty" aria-label="Not available yet">
      <p className="eyebrow">NOT AVAILABLE YET</p>
      <div className="screener-empty-body">{children}</div>
    </section>
  )
}
