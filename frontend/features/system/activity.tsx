'use client'

import Link from 'next/link'
import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import type { ActivityEvent, ActivityFeedMessage } from '@/lib/api'
import { actionWords, actorWords, newsworthy } from '@/lib/activity-feed'
import { momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { useWebSocketChannel } from '@/lib/ws'

const KEPT = 60

/** What people and the app's own parts did, as it happens: the audit log's rows, in words. */
export function Activity() {
  const { role } = useAuth()
  const [events, setEvents] = useState<ActivityEvent[]>([])
  useWebSocketChannel<ActivityFeedMessage>('/ws/activity-feed', {}, (message) => {
    // The backfill arrives oldest first: keep the newest, newest first, like the live events.
    if (message.type === 'backfill') setEvents(message.events.slice(-KEPT).reverse())
    else if (message.type === 'event') setEvents((now) => [message.event, ...now].slice(0, KEPT))
  })
  const news = newsworthy(events)

  return (
    <Panel
      title="What was done"
      note="By people and by the app itself. Sign-ins are left out."
      actions={can(role, 'GET /api/v1/audit/entries') && <Link className="more-link" href="/system/audit">Everything, in the audit log</Link>}
    >
      {news.length === 0 ? <Empty>Nothing lately. What is done anywhere in the app shows here as it happens.</Empty> : (
        <ScrollBox label="What was done lately">
          <ul className="plain-list did-list">
            {news.map((e) => (
              <li key={e.id}>
                <b>{actionWords(e.action)}</b>
                <small>{actorWords(e.actor)}, <time dateTime={e.created_at}>{momentShort(e.created_at)}</time></small>
              </li>
            ))}
          </ul>
        </ScrollBox>
      )}
    </Panel>
  )
}
