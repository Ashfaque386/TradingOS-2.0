'use client'

import { useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { PageHeader } from '@/components/ui/page-header'
import type { SignoffSnapshot } from '@/lib/api'
import { useWebSocketChannel } from '@/lib/ws'
import { Activity } from './activity'
import { Brokers, Models, useConnections } from './connections'
import { NeedsYou } from './engine-alerts'
import { Machine } from './machine'
import { Schedule } from './schedule'

/** Whether anything needs a person; then what the app is connected to, what it does by itself and what
 * was done in it. */
export function HealthView() {
  const links = useConnections()
  const [waiting, setWaiting] = useState<SignoffSnapshot | null>(null)
  useWebSocketChannel<SignoffSnapshot>('/ws/sign-off-queue', {}, setWaiting)
  return (
    <div className="view">
      <PageHeader title="Health">Whether anything needs you, what the app is connected to, and what it does by itself.</PageHeader>
      <NeedsYou signOffs={waiting?.approvals.length ?? 0} />
      {links.error && <ErrorNotice message={`Could not load what the app is connected to: ${links.error}`} onRetry={() => void links.refresh()} />}
      <div className="cols">
        <div className="stack">
          <Brokers links={links} />
          <Schedule />
        </div>
        <div className="stack">
          <Models links={links} />
          <Machine />
          <Activity />
        </div>
      </div>
    </div>
  )
}
