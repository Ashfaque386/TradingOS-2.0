'use client'

import Link from 'next/link'
import { ValuePanels } from '@/features/settings/value-panels'

/** What the desk trades, how much and how: src/orchestrator reads every value here. */
export function TradingDesk() {
  return (
    <ValuePanels
      page="trading-desk"
      after={{
        'Paper or live': (
          <>Live is refused until the desk&rsquo;s own record is good enough and a second person has agreed. <Link className="more-link" href="/system/go-live">See where that stands</Link></>
        ),
      }}
    />
  )
}
