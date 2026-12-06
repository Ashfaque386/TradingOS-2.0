import { Suspense } from 'react'
import { OrderBlockChartView } from '@/components/screener/order-block-chart'

// The stock comes from the address (?symbol=), read on the client; Suspense lets the rest of the
// page render first (Next.js: useSearchParams in a statically rendered route).
export default function OrderBlockChartPage() {
  return (
    <Suspense fallback={<p role="status" className="screener-muted text-sm">Loading the chart…</p>}>
      <OrderBlockChartView />
    </Suspense>
  )
}
