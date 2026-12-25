import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { Brokers } from '@/features/settings/brokers'

// How a sign-in went is in the address the broker sends you back to, read on the client.
export default function BrokersPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading the brokers…</Empty>}>
      <Brokers />
    </Suspense>
  )
}
