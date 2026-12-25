'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { Empty, ScrollBox } from '@/components/ui/panel'
import type { OrchestratorDecision } from '@/lib/api'
import { dayNamed } from '@/lib/format'
import { agentName, clock12, foldRepeats } from '@/lib/today'

function initials(agent: string | null): string {
  const words = agentName(agent).split(' ')
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase()
}

// What each agent decided and why, newest first. The newest line is typed out once, the first time it
// arrives; everything else, and everything for anyone who prefers less motion, shows whole.
export function AgentFeed({ decisions, today, reduceMotion }: { decisions: OrchestratorDecision[]; /** Lines from another day say which. */ today: string | null; reduceMotion: boolean }) {
  const said = useMemo(() => foldRepeats(decisions), [decisions])
  const newest = said[0]?.decision ?? null
  const seen = useRef<string | null>(null)
  const [typed, setTyped] = useState<{ id: string; n: number } | null>(null)

  useEffect(() => {
    if (!newest || newest.id === seen.current) return
    const first = seen.current === null
    seen.current = newest.id
    if (first || reduceMotion) return // the page's first read is history, not news
    let n = 0
    let frame = 0
    const step = () => {
      n += 3
      setTyped({ id: newest.id, n })
      if (n < newest.reason.length) frame = requestAnimationFrame(step)
      else setTyped(null)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [newest, reduceMotion])

  if (said.length === 0) return <Empty>Nothing yet. Each step the desk takes shows here, with its reason.</Empty>
  return (
    <ScrollBox label="What the agents said" tall>
      <ol className="feed" aria-live="polite" aria-relevant="additions">
        {said.map(({ decision: d, times }) => (
          <li key={d.id}>
            <span className="feed-who" aria-hidden="true">{initials(d.agent)}</span>
            <div>
              <div className="feed-head">
                <b>{agentName(d.agent)}{d.symbol && <span>, {d.symbol}</span>}</b>
                <time dateTime={d.at}>{today !== null && d.day !== today ? `${dayNamed(d.day)}, ` : ''}{clock12(d.at)}</time>
              </div>
              <p>
                {typed?.id === d.id ? d.reason.slice(0, typed.n) : d.reason}
                {times > 1 && <span className="tag tag-small">{times} times</span>}
              </p>
            </div>
          </li>
        ))}
      </ol>
    </ScrollBox>
  )
}
