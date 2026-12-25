'use client'

import Link from 'next/link'
import { useState } from 'react'
import { Panel } from '@/components/ui/panel'
import { many, results } from '@/lib/format'
import { type Breakout, type Funnel, type FunnelStepId, PLAYBOOK_LABEL, agentRole, clock12, swarm } from '@/lib/today'
import { useWidth } from '@/lib/use-width'

const stockHref = (symbol: string) => `/markets/stock?symbol=${encodeURIComponent(symbol)}`

// How the day came down from every F&O stock to what was traded, a step at a time. Pick a step to see
// what is in it; it opens on the odds, the step that decides most days.
export function DayFunnel({ funnel, list, watched, breakouts, playbooksOn, running }: { funnel: Funnel; list: { stocks: number; indices: number } | null; watched: string[]; breakouts: Breakout[]; playbooksOn: boolean; running: boolean }) {
  const [picked, setPicked] = useState<FunnelStepId>('checked')
  const step = funnel.steps.find((s) => s.id === picked)!
  const traded = funnel.steps.find((s) => s.id === 'traded')!.count
  const title = traded ? `${many(traded, 'trade')} taken` : running ? 'No trade yet' : 'No trade'
  return (
    <Panel title={title} note={summary(funnel, watched.length > 0, playbooksOn)}>
      <div className="funnel" role="group" aria-label="The day, step by step">
        {funnel.steps.map((s) => (
          <button key={s.id} type="button" aria-pressed={picked === s.id} onClick={() => setPicked(s.id)}>
            <strong>{s.count ?? '—'}</strong>
            <span>{s.label}</span>
          </button>
        ))}
      </div>
      <div className="funnel-detail" aria-live="polite">
        <StepDetail id={step.id} funnel={funnel} list={list} watched={watched} breakouts={breakouts} />
        <p className="funnel-agent">Done by the {agentRole(step.agent)}.</p>
      </div>
    </Panel>
  )
}

function summary(funnel: Funnel, chosen: boolean, playbooksOn: boolean): string {
  if (!chosen) return 'The stocks to watch are chosen at 9:30 AM on a trading day, once the opening range is set.'
  if (!playbooksOn) return 'The playbooks are off, so setups are noted and not traded.'
  if (!funnel.checks.length) return 'No setup has reached the odds yet.'
  const passed = funnel.checks.filter((c) => c.passed).length
  const rule = funnel.needs === null ? 'enough' : results(funnel.needs, 1)
  return `The odds were worked out for ${many(funnel.checks.length, 'setup')}. ${passed ? `${passed} passed.` : `None was expected to make ${rule} after costs.`}`
}

function StepDetail({ id, funnel, list, watched, breakouts }: { id: FunnelStepId; funnel: Funnel; list: { stocks: number; indices: number } | null; watched: string[]; breakouts: Breakout[] }) {
  if (id === 'scanned') return <p>The whole F&amp;O list, checked every minute{list ? `: ${many(list.stocks, 'stock')} and ${many(list.indices, 'index', 'indices')}` : ''}.</p>
  if (id === 'watched') {
    return watched.length ? (
      <>
        <p>The most traded stocks of the first 15 minutes, and the two indices.</p>
        <ul className="chips">{watched.map((s) => <li key={s}><Link className="tag" href={stockHref(s)}>{s}</Link></li>)}</ul>
      </>
    ) : <p>Nothing is being watched.</p>
  }
  if (id === 'setups') {
    return (
      <>
        {funnel.setups.length > 0 && <p>{funnel.setups.map((s) => `${PLAYBOOK_LABEL[s.playbook]}: ${s.count}`).join('. ')}.</p>}
        {breakouts.length > 0 ? (
          <ul className="chips" aria-label="Broke out of the opening range">
            {breakouts.map((b) => (
              <li key={b.symbol}>
                <Link className={`tag ${b.side === 'buy' ? 'tag-up' : 'tag-down'}`} href={stockHref(b.symbol)}>
                  {b.symbol} {b.side === 'buy' ? 'above' : 'below'}, {clock12(b.at)}
                </Link>
              </li>
            ))}
          </ul>
        ) : <p>No stock has broken out of its opening range.</p>}
      </>
    )
  }
  if (id === 'checked') return <OddsStrip funnel={funnel} />
  if (id === 'passed') {
    if (funnel.stopped.length) {
      return <ul className="funnel-list">{funnel.stopped.map((s) => <li key={`${s.symbol}${s.playbook}`}><b>{s.symbol}</b> {s.playbook && PLAYBOOK_LABEL[s.playbook]}, {clock12(s.at)}: {s.reason}</li>)}</ul>
    }
    if (funnel.checks.some((c) => c.passed)) return <p>Every setup that passed the odds was traded.</p>
    return funnel.best
      ? <p>None. The closest was {funnel.best.symbol} at {results(funnel.best.afterCosts)}{funnel.needs !== null && `; the desk asks for ${results(funnel.needs)} after costs`}.</p>
      : <p>None. Size and the risk limits are checked once a setup passes the odds.</p>
  }
  return funnel.steps.at(-1)!.count
    ? <p>They are listed under the trades below.</p>
    : <p>None.{funnel.checks.length > 0 && funnel.needs !== null && ` That is the ${results(funnel.needs, 1)} rule doing its job, not a fault.`}</p>
}

const HEIGHT = 150
const AXIS = HEIGHT - 28

/** Every setup's expected result after costs on one line, and the line it had to be past. */
function OddsStrip({ funnel }: { funnel: Funnel }) {
  const [box, width] = useWidth<HTMLDivElement>(640)
  const [shown, setShown] = useState<number | null>(null)
  const known = funnel.checks.filter((c) => c.afterCosts !== null)
  const unknown = funnel.checks.length - known.length
  if (!known.length) return <p>No setup&apos;s odds have been worked out{unknown ? `; ${unknown} had too little history` : ''}.</p>
  const values = known.map((c) => c.afterCosts as number)
  const least = Math.min(-0.5, ...values)
  const most = Math.max((funnel.needs ?? 0) + 0.3, ...values)
  const step = most - least > 3 ? 1 : 0.5
  const x = (v: number) => 18 + ((width - 36) * (v - least)) / (most - least)
  const dots = swarm(known.map((c) => ({ item: c, x: x(c.afterCosts as number) })), AXIS - 9)
  const ticks: number[] = []
  for (let v = Math.ceil(least / step) * step; v <= most; v += step) ticks.push(Number(v.toFixed(2)))
  const picked = shown === null ? funnel.best : known[shown]
  return (
    <div ref={box}>
      <svg className="odds-strip" width={width} height={HEIGHT} role="img" aria-label={`What each of ${known.length} setups was expected to make after costs, from ${results(Math.min(...values))} to ${results(Math.max(...values))}`}>
        {funnel.needs !== null && (
          <>
            <rect className="odds-pass" x={x(funnel.needs)} y={14} width={Math.max(0, width - 18 - x(funnel.needs))} height={AXIS - 14} rx={6} />
            <line className="odds-rule" x1={x(funnel.needs)} x2={x(funnel.needs)} y1={14} y2={AXIS} />
            <text x={x(funnel.needs) - 8} y={26} textAnchor="end">Needs {results(funnel.needs, 1)}</text>
          </>
        )}
        <line className="odds-axis" x1={18} x2={width - 18} y1={AXIS} y2={AXIS} />
        {ticks.map((v) => <text key={v} x={x(v)} y={HEIGHT - 9} textAnchor="middle">{v === 0 ? '0' : results(v, step === 1 ? 0 : 1)}</text>)}
        {dots.map(({ item, x: cx, y }) => {
          const i = known.indexOf(item)
          return (
            <circle key={i} className={item === picked ? 'odds-dot odds-dot-best' : item.passed ? 'odds-dot odds-dot-pass' : 'odds-dot'} cx={cx} cy={y} r={5.5} onMouseEnter={() => setShown(i)} onMouseLeave={() => setShown(null)} />
          )
        })}
      </svg>
      {picked && <p className="odds-picked"><b>{picked.symbol}</b>{picked.playbook && `, ${PLAYBOOK_LABEL[picked.playbook].toLowerCase()}`}, {clock12(picked.at)}: {results(picked.afterCosts)} after costs{shown === null ? ', the closest' : ''}.</p>}
      <details className="more">
        <summary>All {funnel.checks.length} checks, with the reason</summary>
        <ul className="funnel-list">
          {[...funnel.checks].sort((a, b) => (b.afterCosts ?? -99) - (a.afterCosts ?? -99)).map((c, i) => (
            <li key={i}><b>{c.symbol}</b> {c.playbook && PLAYBOOK_LABEL[c.playbook]}, {clock12(c.at)}, <b>{results(c.afterCosts)}</b>. {c.reason}</li>
          ))}
        </ul>
      </details>
    </div>
  )
}
