'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Modal } from '@/components/ui/modal'
import { Empty, Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { type AgentSummary, type SkillCatalogEntry, getAgents, getSkillCatalog, patchAgentSettings } from '@/lib/api'
import { editFailure, skillName, skillTags, skillsAfter } from '@/lib/gateway-edit'
import { many } from '@/lib/format'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

/** The skills the app comes with, and which agents may use each: a choice from a fixed set, made on the
 * same configuration as an agent's own Skills tab. */
export function SkillsSetup() {
  const agents = useQuery('agents', getAgents)
  const catalog = useQuery('skill-catalog', getSkillCatalog)
  const [open, setOpen] = useState<string | null>(null)
  const team = agents.data ?? []
  const skill = catalog.data?.find((s) => s.skill_id === open)
  const error = catalog.error ?? agents.error

  return (
    <Panel title="Skills" note="The app comes with these. An agent can use only the ones it is given.">
      {error && <ErrorNotice message={`Could not load the skills: ${error}`} onRetry={() => { void catalog.refresh(); void agents.refresh() }} />}
      {!catalog.data && !error && <Empty role="status">Loading…</Empty>}
      <ul className="skill-list">
        {(catalog.data ?? []).map((s) => {
          const held = team.filter((a) => a.skills.includes(s.skill_id)).length
          return (
            <li key={s.skill_id} data-testid={`skill-${s.skill_id}`}>
              <div>
                <b>{skillName(s.skill_id)}</b>
                {skillTags(s).map((tag) => <span key={tag} className={`tag tag-small ${tag === 'Placeholder' ? '' : 'tag-warn'}`}>{tag}</span>)}
                <p>{s.summary}</p>
              </div>
              <button type="button" className="btn btn-small" onClick={() => setOpen(s.skill_id)} aria-label={`Who may use ${skillName(s.skill_id)}`}>
                {held === 0 ? 'No agent' : held === team.length ? 'Every agent' : many(held, 'agent')}
              </button>
            </li>
          )
        })}
      </ul>
      {skill && <WhoMayUse skill={skill} agents={team} onChanged={() => agents.refresh()} onClose={() => setOpen(null)} />}
    </Panel>
  )
}

function WhoMayUse({ skill, agents, onChanged, onClose }: { skill: SkillCatalogEntry; agents: AgentSummary[]; onChanged: () => Promise<void>; onClose: () => void }) {
  const { role } = useAuth()
  const canEdit = can(role, 'PATCH /api/v1/agents/{agent_id}')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function change(agent: AgentSummary, give: boolean) {
    setBusy(true)
    setError(null)
    try {
      if (agent.config_version_id === null) return setError('The configuration has not loaded yet, so nothing can be changed.')
      await patchAgentSettings(agent.agent_id, { skills: skillsAfter(agent.skills, skill.skill_id, give) }, agent.config_version_id)
      await onChanged()
    } catch (err) {
      const failure = editFailure(err, 'That change was not saved. Try again.')
      setError(failure.message)
      if (failure.stale) await onChanged()
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`Who may use ${skillName(skill.skill_id)}`} description={skill.summary} onClose={onClose}>
      {error && <ErrorNotice message={error} />}
      {!canEdit && <p className="note">Only an administrator can change this.</p>}
      <ul className="who-list">
        {agents.map((a) => (
          <li key={a.agent_id}>
            <span>{a.display_name}</span>
            <Switch label={a.display_name} checked={a.skills.includes(skill.skill_id)} disabled={!canEdit || busy} onChange={(on) => void change(a, on)} />
          </li>
        ))}
      </ul>
      <div className="ui-modal-foot"><button type="button" className="btn" onClick={onClose}>Done</button></div>
    </Modal>
  )
}
