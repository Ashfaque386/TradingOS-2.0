'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Meter, Pair, Pairs } from '@/components/ui/figures'
import { Empty, Panel } from '@/components/ui/panel'
import { getSystemVitals } from '@/lib/api'
import { many } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

/** `3 days`, `5 hours`, `20 minutes`: the largest unit that fits, whole. */
function upFor(seconds: number): string {
  if (seconds >= 86_400) return many(Math.floor(seconds / 86_400), 'day')
  if (seconds >= 3600) return many(Math.floor(seconds / 3600), 'hour')
  return many(Math.max(1, Math.floor(seconds / 60)), 'minute')
}

const TIGHT = 85

/** The computer the app runs on, and how quickly an order reaches the broker. */
export function Machine() {
  const vitals = usePolling(getSystemVitals, { intervalMs: 30_000 })
  const v = vitals.data
  const p95 = v?.latency.order_dispatch_p95_ms ?? null
  return (
    <Panel title="The computer it runs on">
      {vitals.error && <ErrorNotice message={`Could not read it: ${vitals.error}`} onRetry={() => void vitals.refresh()} />}
      {!v && !vitals.error && <Empty role="status">Loading…</Empty>}
      {v && (
        <Pairs label="The computer it runs on">
          <Load label="Processor" percent={v.host.cpu_percent} />
          <Load label="Memory" percent={v.host.memory_percent} />
          <Pair name="Running for">{upFor(v.host.uptime_seconds)}</Pair>
          <Pair name={`Orders to the broker, limit ${v.latency.budget_ms} ms`} tone={p95 !== null && p95 > v.latency.budget_ms ? 'warn' : ''}>{p95 === null ? 'None lately' : `${Math.round(p95)} ms`}</Pair>
        </Pairs>
      )}
    </Panel>
  )
}

function Load({ label, percent }: { label: string; percent: number }) {
  const tone = percent >= TIGHT ? 'warn' : ''
  return <Pair name={label} tone={tone}><span className="load"><Meter share={percent / 100} tone={tone} />{Math.round(percent)}%</span></Pair>
}
