'use client'

import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type OrchestratorDecision, getOrchestratorDecisions } from '@/lib/api'
import { dayShort, many, results } from '@/lib/format'
import { agentName, clock12, floorFrom, foldRepeats, funnelFrom } from '@/lib/today'
import { useQuery } from '@/lib/use-query'

/** What the trading desk made of this stock on the day shown (today when `day` is null): whether it was
 * watched, what was decided about it, by whom, and why, in the desk's own words. */
export function DeskView({ symbol, day }: { symbol: string; day: string | null }) {
  const query = useQuery(`desk:${day ?? 'today'}`, () => getOrchestratorDecisions({ day: day ?? undefined, limit: 1000 }), { intervalMs: day ? undefined : 30_000 })
  const all = query.data
  return (
    <Panel title="What the desk made of it" note={all ? summary(all, symbol) : undefined}>
      {query.error && !all && <ErrorNotice message={`The desk’s decisions could not be loaded: ${query.error}`} onRetry={() => void query.refresh()} />}
      {!all && !query.error && <Empty role="status">Loading…</Empty>}
      {all && <DeskLines decisions={all.filter((d) => d.symbol === symbol)} day={day} />}
    </Panel>
  )
}

function DeskLines({ decisions, day }: { decisions: OrchestratorDecision[]; day: string | null }) {
  if (decisions.length === 0) return <Empty>Nothing was decided about it {day ? `on ${dayShort(day)}` : 'today'}.</Empty>
  return (
    <ScrollBox label="The desk’s decisions about this stock">
      <ul className="desk-lines">
        {foldRepeats(decisions).map(({ decision: d }) => (
          <li key={d.id}>
            <small>{clock12(d.at)}, {agentName(d.agent)}</small>
            {d.reason}
          </li>
        ))}
      </ul>
    </ScrollBox>
  )
}

function summary(all: OrchestratorDecision[], symbol: string): string {
  const floor = floorFrom(all)
  const checks = funnelFrom(all, floor).checks.filter((c) => c.symbol === symbol)
  const watched = floor.watched.includes(symbol) ? 'Watched.' : 'Not on the day’s watchlist.'
  if (checks.length === 0) return watched
  const passed = checks.filter((c) => c.passed).length
  const best = Math.max(...checks.map((c) => c.afterCosts ?? -Infinity))
  return `${watched} ${many(checks.length, 'setup')} checked, ${passed === 0 ? 'none' : passed} passed${Number.isFinite(best) ? `; the best was ${results(best)} after costs` : ''}.`
}
