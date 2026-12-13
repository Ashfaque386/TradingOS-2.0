'use client'

import { useEffect, useRef, useState } from 'react'
import type { OrchestratorDecision } from '@/lib/api'
import { clock12 } from '@/lib/today'

const AGENT_TONE: Record<string, string> = {
  'scheduler-agent': 'tone-scheduler',
  'screener-agent': 'tone-screener',
  'market-analyst': 'tone-analyst',
  'risk-manager': 'tone-risk',
}

function initials(agent: string | null): string {
  if (!agent) return 'OP'
  return agent
    .replace(/-agent$/, '')
    .split('-')
    .map((w) => w[0]?.toUpperCase() ?? '')
    .join('')
    .slice(0, 2)
}

// What each agent decided, newest first. The newest line is typed out once, the first time it
// arrives; everything else, and everything for anyone who prefers less motion, shows whole.
export function AgentChatter({ decisions, reduceMotion }: { decisions: OrchestratorDecision[]; reduceMotion: boolean }) {
  const newest = decisions[0]?.id ?? null
  const seen = useRef<string | null>(null)
  const [typed, setTyped] = useState<{ id: string; n: number } | null>(null)

  useEffect(() => {
    if (!newest || newest === seen.current) return
    const first = seen.current === null
    seen.current = newest
    if (first || reduceMotion) return // the page's first read is history, not news
    const text = decisions[0].reason
    let n = 0
    let frame = 0
    const step = () => {
      n += 3
      setTyped({ id: newest, n })
      if (n < text.length) frame = requestAnimationFrame(step)
      else setTyped(null)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [newest, decisions, reduceMotion])

  if (decisions.length === 0) {
    return <p className="chatter-empty">Nothing yet today. Each step the orchestrator takes shows here, with its reason.</p>
  }
  return (
    <ol className="chatter" aria-live="polite" aria-relevant="additions">
      {decisions.map((d) => {
        const typing = typed?.id === d.id
        return (
          <li key={d.id} className={typing ? 'chatter-typing' : undefined}>
            <span className={`chatter-avatar ${AGENT_TONE[d.agent ?? ''] ?? 'tone-operator'}`} aria-hidden="true">
              {initials(d.agent)}
            </span>
            <div>
              <div className="chatter-who">
                <b>{d.agent ?? 'operator'}</b> · <time dateTime={d.at}>{clock12(d.at)}</time>
                {d.symbol ? <> · {d.symbol}</> : null}
              </div>
              <p>{typing ? d.reason.slice(0, typed.n) : d.reason}</p>
            </div>
          </li>
        )
      })}
    </ol>
  )
}
