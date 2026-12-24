'use client'

import { STAGES, type Floor, UNIVERSE } from '@/lib/today'

// The trading floor: each step of a day trade is an agent's job, in day-trader-skill's order. A ring
// turns while an agent is working; stocks wait under Watch and move to Entry when they break out.
// With the playbooks on, each later station counts the setups that passed it; off, they stay idle.
export function AgentFloor({ floor, playbooksOn = false }: { floor: Floor; playbooksOn?: boolean }) {
  const hit = new Map(floor.breakouts.map((b) => [b.symbol, b.side]))
  const waiting = floor.watched.filter((s) => !hit.has(s))
  return (
    <div className="floor">
      <ol className="floor-stages">
        {STAGES.map((stage, i) => (
          <li key={stage.name} className={`floor-stage ${floor.live[i] ? 'floor-stage-live' : 'floor-stage-idle'}`}>
            <span className="floor-name">{stage.name}</span>
            {floor.live[i] && <span className="floor-ring motion-essential" aria-hidden="true" />}
            <strong className="floor-count">{floor.counts[i]}</strong>
            <span className="floor-agent">{stage.agent}</span>
            {i === 1 && waiting.length > 0 && (
              <ul className="floor-chips" aria-label="Watched, no breakout yet">
                {waiting.map((s) => <li key={s}>{s}</li>)}
              </ul>
            )}
            {i === 2 && floor.breakouts.length > 0 && (
              <ul className="floor-chips" aria-label="Broke out">
                {floor.breakouts.map((b) => (
                  <li key={b.symbol} className={b.side === 'sell' ? 'floor-chip-down' : 'floor-chip-up'}>
                    {b.symbol}
                    <span className="sr-only">{b.side === 'sell' ? ', broke below' : ', broke out above'}</span>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ol>
      {!playbooksOn && <p className="floor-note">The playbooks are off: exit plan, odds, size, risk and order wait.</p>}
      <dl className="floor-funnel">
        <div><dt>F&amp;O stocks scanned</dt><dd>{floor.watched.length ? UNIVERSE : '—'}</dd></div>
        <div><dt>watched today</dt><dd>{floor.watched.length}</dd></div>
        <div>
          <dt>
            broke out ({floor.breakouts.filter((b) => b.side === 'buy').length} up,{' '}
            {floor.breakouts.filter((b) => b.side === 'sell').length} down)
          </dt>
          <dd>{floor.breakouts.length}</dd>
        </div>
        <div><dt>traded{playbooksOn ? '' : ': playbooks off'}</dt><dd>{floor.counts[7]}</dd></div>
      </dl>
    </div>
  )
}
