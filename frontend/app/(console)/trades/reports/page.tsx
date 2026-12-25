import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { ReportsView } from '@/features/trades/reports-view'

// Which report is open is in the address, read on the client.
export default function ReportsPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading the reports…</Empty>}>
      <ReportsView />
    </Suspense>
  )
}
