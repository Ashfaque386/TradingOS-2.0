import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { SetupView } from '@/features/agents/setup-view'

// Which view is open is in the address, read on the client.
export default function SetupPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading…</Empty>}>
      <SetupView />
    </Suspense>
  )
}
