import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { StockView } from '@/features/markets/stock/stock-view'

// The stock comes from the address (?symbol=), read on the client; Suspense lets the rest of the
// page render first (Next.js: useSearchParams in a statically rendered route).
export default function StockPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading the stock…</Empty>}>
      <StockView />
    </Suspense>
  )
}
