'use client'

import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useState } from 'react'
import { Panel } from '@/components/ui/panel'
import { dayLong, many, profit, profitShort } from '@/lib/format'
import { calendarMonths, intensity } from '@/lib/journal'

/** Each trading day's profit after costs, a month at a time. A day with a trade can be picked. */
export function ProfitCalendar({ days, from, to, picked, onPick }: { days: Map<string, { net: number; trades: number }>; from: string; to: string; picked: string | null; onPick: (day: string | null) => void }) {
  const months = calendarMonths(from, to)
  const [back, setBack] = useState(0) // months back from the last one
  const at = Math.max(0, months.length - 1 - back)
  const month = months[at]
  const largest = Math.max(0, ...[...days.values()].map((d) => Math.abs(d.net)))
  if (!month) return null
  return (
    <Panel
      title={month.label}
      note="After costs. Pick a day to see its trades."
      actions={
        months.length > 1 && (
          <div className="month-steps">
            <button type="button" className="icon-btn" aria-label="Month before" disabled={at === 0} onClick={() => setBack(back + 1)}><ChevronLeft aria-hidden="true" /></button>
            <button type="button" className="icon-btn" aria-label="Month after" disabled={at === months.length - 1} onClick={() => setBack(Math.max(0, back - 1))}><ChevronRight aria-hidden="true" /></button>
          </div>
        )
      }
    >
      <div className="month-box"><div className="month">
        {['Mon', 'Tue', 'Wed', 'Thu', 'Fri'].map((d) => <small key={d} aria-hidden="true">{d}</small>)}
        {month.weeks.flat().map((day, i) => {
          if (!day) return <span key={i} />
          const d = days.get(day)
          return (
            <button
              key={i}
              type="button"
              className={d ? (d.net >= 0 ? 'month-up' : 'month-down') : ''}
              style={d ? ({ '--strength': `${Math.round(12 + 34 * Math.sqrt(intensity(d.net, largest)))}%` } as React.CSSProperties) : undefined}
              aria-label={`${dayLong(day)}: ${d ? `${profit(d.net)} from ${many(d.trades, 'trade')}` : 'no trade'}`}
              aria-pressed={d ? picked === day : undefined}
              aria-current={day === to ? 'date' : undefined}
              disabled={!d}
              onClick={() => onPick(picked === day ? null : day)}
            >
              {Number(day.slice(8))}
              {d && <b data-long={Math.abs(d.net) >= 10_000 || undefined}><span className="month-full">{profit(d.net)}</span><span className="month-short">{profitShort(d.net)}</span></b>}
            </button>
          )
        })}
      </div></div>
    </Panel>
  )
}
