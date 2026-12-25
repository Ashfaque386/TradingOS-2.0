'use client'

import Link from 'next/link'
import { ValuePanels } from '@/features/settings/value-panels'

/** The boards on Markets: how prices are read, how long they are kept, and what they tell you. */
export function ScreenerSettings() {
  return <ValuePanels page="screener" after={{ 'The boards': <Link className="more-link" href="/markets">See the boards</Link> }} />
}
