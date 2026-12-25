'use client'

import Link from 'next/link'
import { useConsoleState } from '@/components/shell/console-state'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { getJournal, getOrchestratorPnl } from '@/lib/api'
import { dayShort, many, profit, rupees, tone } from '@/lib/format'
import { FIRST_DAY, byDay, weekStart } from '@/lib/journal'
import { usePolling } from '@/lib/use-polling'

// The money, first and last: what today made after costs, the week and the whole run behind it, and
// whether anything has been stopped.
export function MoneyPanel({ today }: { today: string | null }) {
  const { killSwitch } = useConsoleState()
  const pnl = usePolling(() => getOrchestratorPnl(), { intervalMs: 20_000 })
  const mode = pnl.data?.mode ?? 'paper'
  const record = usePolling(() => getJournal(FIRST_DAY, today ?? undefined, mode), { intervalMs: 60_000, enabled: today !== null && pnl.data !== null })

  const days = record.data ? [...byDay(record.data).entries()].sort(([a], [b]) => (a < b ? -1 : 1)) : null
  const sum = (from: string) => (days ?? []).filter(([day]) => day >= from).reduce((total, [, d]) => total + d.net, 0)
  const p = pnl.data
  const switches = [['paper', killSwitch.paper], ['live', killSwitch.live]] as const
  const tripped = switches.filter(([, k]) => k?.tripped)
  const unread = switches.filter(([, k]) => k === null)

  return (
    <section className="panel money" aria-label="Money and safety">
      <div>
        <h2>{mode === 'live' ? 'Live' : 'Paper'} profit today</h2>
        <p className={`money-big ${tone(p?.realized_net)}`}>{profit(p?.realized_net)}</p>
        <p className="note">{p ? (p.closed ? `${many(p.closed, 'trade')} closed: ${profit(p.realized_gross)} before ${rupees(p.realized_costs)} of costs` : 'No trade closed today') : 'Reading the book…'}</p>
      </div>
      {pnl.error && <ErrorNotice message={`Today's profit is not updating: ${pnl.error}`} onRetry={() => void pnl.refresh()} />}
      <Pairs>
        <Pair name="Open trades" tone={p?.open ? tone(p.open_net) : ''}>{!p ? '—' : p.open ? `${p.open}, ${profit(p.open_net)}` : 'None'}</Pair>
        <Pair name="This week" tone={days && today ? tone(sum(weekStart(today))) : ''}>{days && today ? profit(sum(weekStart(today))) : '—'}</Pair>
        <Pair name={days?.length ? `Since ${dayShort(days[0][0])}` : 'Since the start'} tone={days ? tone(sum(FIRST_DAY)) : ''}>{days ? profit(sum(FIRST_DAY)) : '—'}</Pair>
        <Pair name="Kill switch" tone={tripped.length ? 'down' : unread.length ? 'warn' : 'up'}>
          {tripped.length ? `Tripped, ${tripped.map(([m]) => m).join(' and ')}` : unread.length ? `Could not read ${unread.map(([m]) => m).join(' and ')}` : 'Ready'}
        </Pair>
      </Pairs>
      {tripped.map(([m, k]) => <p key={m} className="note">{m === 'paper' ? 'Paper' : 'Live'}: {k?.trip_reason ?? 'no reason recorded'}</p>)}
      <Link className="more-link" href="/trades">Every trade</Link>
    </section>
  )
}
