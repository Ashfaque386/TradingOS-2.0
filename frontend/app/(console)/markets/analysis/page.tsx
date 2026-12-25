import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { DataPage } from '@/features/markets/data/data-page'

// Which view is open is in the address, read on the client; see next.config.mjs for the views that moved.
export default function MarketDataPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading…</Empty>}>
      <DataPage />
    </Suspense>
  )
}
