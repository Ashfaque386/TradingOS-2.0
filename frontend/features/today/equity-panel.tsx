'use client'

import { useState } from 'react'
import { RefreshCw } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { useConsoleState } from '@/components/shell/console-state'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats } from '@/components/ui/figures'
import { Empty, Panel } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { type KillSwitchMode, evaluateKillSwitch, getEquityHistory } from '@/lib/api'
import { buildGeometry, summarize } from '@/lib/equity-chart'
import { momentShort, rupees } from '@/lib/format'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'
import { useWidth } from '@/lib/use-width'

const inr = (value: number | null) => (value === null ? 'unknown' : rupees(value))
const pct = (value: number | null) => (value === null ? 'unknown' : `${value.toFixed(1)}%`)

const OUTCOME_TEXT: Record<string, string> = {
  ok: 'Measured now: within the limit.',
  tripped: 'Measured now: the limit was reached and the kill switch tripped.',
  already_tripped: 'Measured now. The kill switch was already tripped and stays tripped until it is reset.',
  cannot_evaluate: 'Could not be measured, so nothing was judged.',
}

const MODES = [{ id: 'paper', label: 'Paper' }, { id: 'live', label: 'Live' }] as const

/** The equity the kill switch watches, on paper or live. Keyed by the mode, so one never shows the other's. */
export function EquityPanel() {
  const [mode, setMode] = useState<KillSwitchMode>('paper')
  return <EquityOf key={mode} mode={mode} picker={<Segments calm label="Which equity" value={mode} options={MODES} onChange={setMode} />} />
}

/**
 * Equity and drawdown for one mode: the line, the level the kill switch trips at, and every stretch the
 * equity could not be measured shown as a gap. Reads what the drawdown monitor has stored; "Measure now"
 * (risk roles) takes a reading and runs the same check the monitor runs.
 */
function EquityOf({ mode, picker }: { mode: KillSwitchMode; picker: React.ReactNode }) {
  const { role } = useAuth()
  const { refresh: refreshConsole } = useConsoleState()
  const canMeasure = can(role, 'POST /api/v1/kill-switch/{mode}/evaluate')
  const { data, error, refresh } = usePolling(() => getEquityHistory(mode, 400), { intervalMs: 60_000 })
  const [box, width] = useWidth<HTMLDivElement>(900)
  const [measuring, setMeasuring] = useState(false)
  const [measureMessage, setMeasureMessage] = useState<string | null>(null)
  const [measureError, setMeasureError] = useState<string | null>(null)

  async function measureNow() {
    setMeasuring(true)
    setMeasureError(null)
    try {
      const result = await evaluateKillSwitch(mode)
      setMeasureMessage(OUTCOME_TEXT[result.outcome] ?? result.outcome)
      await Promise.all([refresh(), refreshConsole()])
    } catch (err) {
      setMeasureError(err instanceof Error && err.message ? err.message : 'Could not measure the equity')
    } finally {
      setMeasuring(false)
    }
  }

  const snapshots = data?.snapshots ?? []
  const threshold = data?.threshold_pct ?? 15
  const summary = summarize(snapshots, threshold)
  const geometry = buildGeometry(snapshots, threshold, width, 170, { left: 4, right: 84, top: 10, bottom: 10 })
  const description = geometry
    ? `${mode} equity ${inr(summary.lastMeasured?.equity ?? null)}, peak ${inr(summary.peak)}, drawdown ${pct(summary.drawdownPct)} of a ${threshold}% limit`
    : `No ${mode} equity has been measured yet`

  return (
    <Panel
      title="Equity and drawdown"
      note={`The kill switch trips when ${mode} equity falls ${threshold}% below its highest point since the last reset.`}
      actions={
        <div className="panel-actions">
          {picker}
          {canMeasure && (
            <button type="button" className="btn btn-small" onClick={() => void measureNow()} disabled={measuring}>
              <RefreshCw className={`size-3 ${measuring ? 'animate-spin' : ''}`} aria-hidden="true" />
              Measure now
            </button>
          )}
        </div>
      }
    >
      {error && <ErrorNotice message={`Could not load the equity history: ${error}`} onRetry={() => void refresh()} />}
      {measureError && <ErrorNotice message={measureError} />}
      {measureMessage && !measureError && <p className="eq-note" role="status">{measureMessage}</p>}

      <Stats label={`${mode} equity`}>
        <Stat label="Equity">{inr(summary.lastMeasured?.equity ?? null)}</Stat>
        <Stat label="Highest">{inr(summary.peak)}</Stat>
        <Stat label={`Drawdown, of ${threshold}%`} tone={summary.headroomPct !== null && summary.headroomPct <= threshold / 3 ? 'warn' : ''}>{pct(summary.drawdownPct)}</Stat>
        <Stat label="Trips at">{inr(summary.tripLevel)}</Stat>
      </Stats>

      {summary.gapNote && (
        <p className="eq-gap" role="status">
          Not measured at the latest reading: {summary.gapNote}. The kill switch does not judge a reading it could not measure.
        </p>
      )}

      <div ref={box} className="eq-box">
      {geometry ? (
        <>
          <svg width={geometry.width} height={geometry.height} role="img" aria-label={description} className="eq-chart">
            {geometry.gaps.map((gap, i) => (
              <rect key={i} x={gap.x1} y={0} width={gap.x2 - gap.x1} height={geometry.height} className="eq-gap-band" />
            ))}
            {geometry.yTicks.map((tick) => (
              <g key={tick.value}>
                <line x1={0} x2={geometry.width - 84} y1={tick.y} y2={tick.y} className="eq-grid" />
                <text x={geometry.width} y={tick.y + 4} textAnchor="end" className="eq-tick">{inr(tick.value)}</text>
              </g>
            ))}
            {geometry.tripPath && <path d={geometry.tripPath} className="eq-trip" fill="none" />}
            {geometry.equityPaths.map((path, i) => <path key={i} d={path} className="eq-line" fill="none" />)}
            {geometry.dots.map((dot, i) => <circle key={i} cx={dot.x} cy={dot.y} r={3.5} className="eq-dot" />)}
          </svg>
          <p className="eq-legend">
            <span className="eq-key eq-key-line" />Equity <span className="eq-key eq-key-trip" />Where the kill switch trips{' '}
            <span className="eq-key eq-key-gap" />Could not be measured
          </p>
        </>
      ) : (
        <Empty>
          {snapshots.length === 0
            ? `No equity has been measured yet. The monitor reads it every minute while the market is open and once at the close.${canMeasure ? ' You can also measure now.' : ''}`
            : 'Every reading so far could not be measured; the reason is above.'}
        </Empty>
      )}
      </div>

      {snapshots.length > 0 && (
        <details className="more">
          <summary>Latest readings</summary>
          <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th scope="col">Time</th><th scope="col">Equity</th><th scope="col">Highest</th><th scope="col">Drawdown</th><th scope="col">Prices</th></tr></thead>
            <tbody>
              {[...snapshots].reverse().slice(0, 10).map((s) => (
                <tr key={s.taken_at}>
                  <td>{momentShort(s.taken_at)}</td>
                  <td>{s.equity === null ? `not measured (${s.note ?? 'unknown'})` : inr(s.equity)}</td>
                  <td>{inr(s.peak_equity)}</td>
                  <td>{pct(s.drawdown_pct)}</td>
                  <td>{s.price_source}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </details>
      )}
    </Panel>
  )
}
