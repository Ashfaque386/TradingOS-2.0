'use client'

import { useConsoleState } from '@/components/shell/console-state'
import { dayStrip } from '@/lib/today'

/**
 * The trading day as a thin line in the top bar, on every page: before the open, the session, the last
 * entries, after the close, and a mark for now. The words beside it say the same thing.
 */
export function DayStrip() {
  const { day, marketHours, loading } = useConsoleState()
  const strip = dayStrip(day, marketHours ? marketHours.is_open : null, loading)
  return (
    <div className="day-strip" data-testid="day-strip">
      <b>{strip.title}</b>
      <div className="day-track" aria-hidden="true">
        {strip.phases.map((phase) => (
          <i key={phase.state} data-phase={phase.state} data-live={strip.open || undefined} style={{ flexGrow: phase.to - phase.from }} />
        ))}
        {strip.now !== null && <em style={{ left: `${strip.now}%` }} />}
      </div>
      {strip.next && <span>{strip.next}</span>}
    </div>
  )
}
