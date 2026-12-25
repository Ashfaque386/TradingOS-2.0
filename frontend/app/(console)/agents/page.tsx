import { Suspense } from 'react'
import { Empty } from '@/components/ui/panel'
import { TeamView } from '@/features/agents/team-view'

// Which agent is open is in the address, read on the client.
export default function TeamPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading the agents…</Empty>}>
      <TeamView />
    </Suspense>
  )
}
