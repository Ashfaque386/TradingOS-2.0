'use client'

import { useMemo, useRef, useState } from 'react'
import { Search } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { type AgentSummary, type AgentWork, getAgents, getAgentsWork } from '@/lib/api'
import { STATE_WORDS, type TeamFilter, filtersFor, initialsOf, stateOf, teamOf } from '@/lib/agents'
import { clockOf, many } from '@/lib/format'
import { can } from '@/lib/permissions'
import { useInAddress } from '@/lib/use-in-address'
import { usePolling } from '@/lib/use-polling'
import { AgentDetail } from './agent-detail'

/** The agents behind the desk: what each did today or is there to do, and one of them in full. Which one
 * is in the address (`?agent=risk-manager`), so search and links open it. */
export function TeamView() {
  const { role } = useAuth()
  const [chosen, choose] = useInAddress('agent')
  const team = usePolling(getAgents, { intervalMs: 15_000 })
  const work = usePolling(() => getAgentsWork(), { intervalMs: 30_000 })
  const [filter, setFilter] = useState<TeamFilter>('all')
  const [search, setSearch] = useState('')
  const detail = useRef<HTMLDivElement>(null)

  const agents = useMemo(() => team.data ?? [], [team.data])
  const today = useMemo(() => new Map((work.data ?? []).map((w) => [w.agent, w])), [work.data])
  const groups = teamOf(agents, filter, search)
  const shown = agents.find((a) => a.agent_id === chosen) ?? agents[0]
  const worked = agents.filter((a) => stateOf(a) === 'worked').length

  function pick(id: string) {
    choose(id)
    // On a narrow screen the agent opens below the list, so go there.
    const top = detail.current?.getBoundingClientRect().top ?? 0
    if (top > window.innerHeight * 0.75) detail.current?.scrollIntoView({ block: 'start' })
  }

  return (
    <div className="view">
      <PageHeader title="Team">
        {agents.length > 0 ? `${many(agents.length, 'agent')} work for the desk; ${worked === 0 ? 'none has done anything yet today' : `${worked} worked today`}. ` : ''}
        They read, check and explain. None of them decides a trade.
      </PageHeader>
      {team.error && <ErrorNotice message={`Could not load the agents: ${team.error}`} onRetry={() => void team.refresh()} />}
      {work.error && <ErrorNotice message={`Today’s work is not loading: ${work.error}`} onRetry={() => void work.refresh()} />}

      <div className="toolbar">
        <label className="find">
          <Search aria-hidden="true" />
          <input type="search" placeholder="Find an agent" aria-label="Find an agent" value={search} onChange={(e) => setSearch(e.target.value)} />
        </label>
        {agents.length > 0 && <Segments calm label="Which agents" value={filter} options={filtersFor(agents)} onChange={setFilter} />}
      </div>

      <div className="team">
        <Panel title="Who does what" className="team-list">
          {groups.length === 0 ? (
            <Empty role="status">{team.data ? 'No agent matches that.' : 'Loading the agents…'}</Empty>
          ) : (
            <ScrollBox label="The agents" tall>
              {groups.map((group) => (
                <section key={group.department} aria-label={group.department}>
                  <h3>{group.department}</h3>
                  <ul className="pick-list">
                    {group.agents.map((a) => (
                      <li key={a.agent_id}><AgentRow agent={a} work={today.get(a.agent_id)} open={a.agent_id === shown?.agent_id} onOpen={() => pick(a.agent_id)} /></li>
                    ))}
                  </ul>
                </section>
              ))}
            </ScrollBox>
          )}
        </Panel>
        <div ref={detail} className="team-one">
          {shown && <AgentDetail key={shown.agent_id} agent={shown} canEdit={can(role, 'PUT /api/v1/agents/{agent_id}/identity')} onChanged={() => void team.refresh()} />}
        </div>
      </div>
    </div>
  )
}

function AgentRow({ agent, work, open, onOpen }: { agent: AgentSummary; work: AgentWork | undefined; open: boolean; onOpen: () => void }) {
  const state = stateOf(agent)
  return (
    <button type="button" className="agent-row" aria-pressed={open} data-state={state} onClick={onOpen}>
      <span className="feed-who" data-emoji={agent.emoji ? '' : undefined} aria-hidden="true">{agent.emoji || initialsOf(agent.display_name)}</span>
      <span>
        <b>{agent.display_name}</b>
        {state === 'off' && <span className="tag tag-small tag-warn">Off</span>}
        <small className="agent-line">
          {work ? `${work.last_at ? `${clockOf(new Date(work.last_at))}: ` : ''}${work.last}` : (agent.daily_task ?? 'Works when a person asks.')}
        </small>
      </span>
      {state === 'worked' && <span className="agent-count" title={STATE_WORDS.worked}>{agent.worked_today}<span className="sr-only"> lines in today’s log</span></span>}
    </button>
  )
}
