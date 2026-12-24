'use client'

import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Bot, LockKeyhole, Plus, RotateCcw, Save, Search, ShieldCheck, X, Zap } from 'lucide-react'
import { useAuth } from '@/components/auth/auth-provider'
import { type AgentActivity, type AgentSettingsPatch, type AgentSummary, type PromptVersion, activatePromptVersion, createPromptVersion, getAgentActivity, getAgentNarration, getAgents, getSkillCatalog, listPromptVersions, patchAgentSettings, putAgentIdentity } from '@/lib/api'
import { TodaysWork } from '@/components/agents/todays-work'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { messageOf } from '@/lib/errors'
import { ErrorNotice } from '@/components/ui/error-notice'
import { TabList } from '@/components/ui/tab-list'
import { editFailure, grantable, narrationGroups, savedWords, skillsAfter, skillTags } from '@/lib/gateway-edit'
import { can } from '@/lib/permissions'
import { indiaStamp } from '@/lib/time'
import { useQuery } from '@/lib/use-query'
import { usePolling } from '@/lib/use-polling'

type AgentStatus = 'worked' | 'idle' | 'on-request' | 'disabled'
type Department = 'Executive' | 'Market Intelligence' | 'Research' | 'Fundamental Research' | 'Quant' | 'Risk & Governance' | 'Portfolio' | 'Operations'

// Phase 19 (docs/phase19-audit.md Part 3.2): this list was found to be a
// hardcoded copy of src.gateway.roster.Department that had drifted --
// adding a department there (Fundamental Research, for the Screener/
// Fundamentals/Valuation agents) silently dropped those agents from the
// org chart entirely, since the department-column filter below never
// matched any entry here. Every value must match that enum exactly.
const departments: { name: Department; color: string; short: string }[] = [
  { name: 'Executive', color: 'var(--ink-violet)', short: 'EXE' }, { name: 'Market Intelligence', color: 'var(--ink-sky)', short: 'MKT' }, { name: 'Research', color: 'var(--ink-indigo)', short: 'RES' }, { name: 'Fundamental Research', color: 'var(--ink-pink)', short: 'FND' }, { name: 'Quant', color: 'var(--ink-cyan-bright)', short: 'QNT' }, { name: 'Risk & Governance', color: 'var(--ink-rose)', short: 'RSK' }, { name: 'Portfolio', color: 'var(--ink-emerald)', short: 'PFM' }, { name: 'Operations', color: 'var(--ink-amber)', short: 'OPS' },
]

const tabs = ['Identity', 'Prompt Versions', 'Skills', 'Heartbeat', 'Activity', 'Narration', 'Enable / Disable']

// From what the agent really did: an enabled agent is not "active" until today's decision log
// has its work in it.
function statusOf(agent: AgentSummary): AgentStatus {
  if (!agent.enabled) return 'disabled'
  if (agent.worked_today > 0) return 'worked'
  return agent.daily_task ? 'idle' : 'on-request'
}

const STATUS_WORDS: Record<AgentStatus, string> = { worked: 'worked today', idle: 'idle today', 'on-request': 'on request', disabled: 'disabled' }

function StatusDot({ status }: { status: AgentStatus }) { return <span className={`agent-status-dot status-${status}`} role="img" aria-label={`Status: ${STATUS_WORDS[status]}`} title={STATUS_WORDS[status]} /> }
function Node({ agent, onClick, selected }: { agent: AgentSummary; onClick: () => void; selected: boolean }) { return <button onClick={onClick} className={`fleet-node ${selected ? 'fleet-node-selected' : ''}`} style={{ '--dept-color': departments.find((d) => d.name === agent.department)?.color } as React.CSSProperties}><span className="node-icon"><Bot className="size-4" /></span><span className="min-w-0 text-left"><strong>{agent.display_name}</strong><small><StatusDot status={statusOf(agent)} />{STATUS_WORDS[statusOf(agent)]}</small></span></button> }

function AgentWorkspace({ agent, onClose, canEdit, onChanged }: { agent: AgentSummary; onClose: () => void; canEdit: boolean; onChanged: () => void }) {
  const [tab, setTab] = useState('Identity')
  const [heartbeat, setHeartbeat] = useState(agent.heartbeat_enabled)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [grantChoice, setGrantChoice] = useState('')
  const [notice, setNotice] = useState<string | null>(null)
  const [identityForm, setIdentityForm] = useState({ name: agent.identity_name, emoji: agent.emoji ?? '', avatar: agent.avatar ?? '', theme: agent.theme ?? '', voice: agent.voice ?? '' })
  const [promptVersions, setPromptVersions] = useState<PromptVersion[]>([])
  const [newPromptContent, setNewPromptContent] = useState('')
  const [activating, setActivating] = useState<PromptVersion | null>(null)
  const [activity, setActivity] = useState<AgentActivity | null>(null)
  const [activityError, setActivityError] = useState<string | null>(null)
  const dept = departments.find((d) => d.name === agent.department) ?? departments[0]
  const catalog = useQuery('skill-catalog', getSkillCatalog)
  const narration = useQuery(`narration:${agent.agent_id}`, () => getAgentNarration(agent.agent_id), { enabled: tab === 'Narration' })

  // When a reload brings new values for this agent, the form follows them (adjusted while rendering,
  // https://react.dev/learn/you-might-not-need-an-effect#adjusting-some-state-when-a-prop-changes).
  const [shownHeartbeat, setShownHeartbeat] = useState(agent.heartbeat_enabled)
  if (shownHeartbeat !== agent.heartbeat_enabled) {
    setShownHeartbeat(agent.heartbeat_enabled)
    setHeartbeat(agent.heartbeat_enabled)
  }
  const identityKey = JSON.stringify([agent.identity_name, agent.emoji, agent.avatar, agent.theme, agent.voice])
  const [shownIdentity, setShownIdentity] = useState(identityKey)
  if (shownIdentity !== identityKey) {
    setShownIdentity(identityKey)
    setIdentityForm({ name: agent.identity_name, emoji: agent.emoji ?? '', avatar: agent.avatar ?? '', theme: agent.theme ?? '', voice: agent.voice ?? '' })
  }

  async function loadPromptVersions() {
    setPromptVersions(await listPromptVersions(agent.agent_id))
  }

  useEffect(() => {
    if (tab === 'Prompt Versions') void listPromptVersions(agent.agent_id).then(setPromptVersions)
    if (tab === 'Activity') {
      getAgentActivity(agent.agent_id)
        .then((result) => {
          setActivity(result)
          setActivityError(null)
        })
        .catch((err) => {
          setActivity(null)
          setActivityError(err instanceof Error && err.message ? err.message : 'Could not load the activity')
        })
    }
  }, [tab, agent.agent_id])

  // Every change to this agent's settings names the config version the page read; the server refuses
  // (and the page reloads) if the config has changed since. Resolves true when it was saved.
  async function save(work: (version: number) => Promise<string>): Promise<boolean> {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      if (agent.config_version_id === null) {
        setError('The gateway configuration has not loaded yet, so nothing can be changed.')
        return false
      }
      setNotice(await work(agent.config_version_id))
      onChanged()
      return true
    } catch (err) {
      const failure = editFailure(err, 'Failed to apply change')
      setError(failure.message)
      if (failure.stale) onChanged()
      return false
    } finally {
      setBusy(false)
    }
  }

  const run = (patch: AgentSettingsPatch) =>
    save(async (version) => savedWords((await patchAgentSettings(agent.agent_id, patch, version)).changed))

  async function saveIdentity() {
    await save(async (version) => {
      await putAgentIdentity(
        agent.agent_id,
        {
          name: identityForm.name.trim() || undefined,
          // "" clears a field; leaving one out would keep the old value
          emoji: identityForm.emoji.trim(),
          avatar: identityForm.avatar.trim(),
          theme: identityForm.theme.trim(),
          voice: identityForm.voice.trim(),
        },
        version,
      )
      return 'Saved: identity.'
    })
  }

  async function submitDraft() {
    if (!newPromptContent.trim()) return
    setBusy(true)
    setError(null)
    try {
      await createPromptVersion(agent.agent_id, newPromptContent)
      setNewPromptContent('')
      await loadPromptVersions()
    } catch (err) {
      setError(messageOf(err, 'Failed to create draft'))
    } finally {
      setBusy(false)
    }
  }

  async function activate(versionId: string) {
    await activatePromptVersion(agent.agent_id, versionId)
    await loadPromptVersions()
  }

  return <aside className="fleet-workspace"><div className="workspace-header"><div><p className="eyebrow">AGENT WORKSPACE</p><h2>{agent.display_name}</h2><p className="workspace-sub"><StatusDot status={statusOf(agent)} /> {agent.department}</p></div><button className="icon-button" onClick={onClose} aria-label="Close workspace"><X /></button></div><TabList label="Agent workspace" className="workspace-tabs">{tabs.map((item) => <button key={item} role="tab" aria-selected={tab === item} tabIndex={tab === item ? 0 : -1} className={tab === item ? 'workspace-tab-active' : ''} onClick={() => setTab(item)}>{item}</button>)}</TabList><div className="workspace-body">
    {error && <ErrorNotice className="mb-3" message={error} />}
    {notice && <p role="status" className="mb-3 text-xs text-emerald-300">{notice}</p>}
    {tab === 'Identity' && <div className="tab-stack"><div className="agent-preview" style={{ '--dept-color': dept.color } as React.CSSProperties}><span className="preview-orb"><Bot className="size-5" /></span><div><p className="eyebrow">AGENT ID</p><strong>{agent.display_name}</strong><small>{agent.agent_id} · {agent.department}</small></div></div>{!agent.has_data_source && <div className="callout callout-cyan"><AlertTriangle /><span>No data for this agent&apos;s subject has been fetched yet: company results come from NSE for subscribed shares, macro figures from MOSPI and RBI, and upcoming macro dates from Settings &gt; Macro calendar. It never makes up a figure.</span></div>}<div className="section-label"><span>DAILY TASK</span></div><p className="muted-copy">{agent.daily_task ?? 'None: it works when a person asks (the strategy pipeline, the chat, the skill registry).'}{agent.worked_today > 0 ? ` Today: ${agent.worked_today} line${agent.worked_today === 1 ? '' : 's'} in the decision log.` : ''}</p><div className="section-label"><span>CAPABILITIES</span></div><div className="skill-grid">{agent.capabilities.map((c) => <span className="skill-chip" key={c}>{c}</span>)}</div><div className="section-label"><span>IDENTITY</span></div><label>Name<input disabled={!canEdit || busy} value={identityForm.name} onChange={(e) => setIdentityForm({ ...identityForm, name: e.target.value })} /></label><label>Emoji<input disabled={!canEdit || busy} value={identityForm.emoji} onChange={(e) => setIdentityForm({ ...identityForm, emoji: e.target.value })} placeholder="e.g. 👑" /></label><label>Avatar URL<input disabled={!canEdit || busy} value={identityForm.avatar} onChange={(e) => setIdentityForm({ ...identityForm, avatar: e.target.value })} placeholder="https://..." /></label><label>Theme<input disabled={!canEdit || busy} value={identityForm.theme} onChange={(e) => setIdentityForm({ ...identityForm, theme: e.target.value })} placeholder="e.g. crimson" /></label><label>Voice<input disabled={!canEdit || busy} value={identityForm.voice} onChange={(e) => setIdentityForm({ ...identityForm, voice: e.target.value })} placeholder="e.g. formal" /></label>{canEdit ? <button disabled={busy} onClick={saveIdentity} className="primary-action"><Save className="size-3.5" /> Save identity</button> : <p className="muted-copy">Identity fields are editable by a System Administrator only.</p>}</div>}
    {tab === 'Prompt Versions' && <div className="tab-stack">{canEdit && <><label>New draft<textarea disabled={busy} value={newPromptContent} onChange={(e) => setNewPromptContent(e.target.value)} placeholder="System prompt content..." /></label><button disabled={busy || !newPromptContent.trim()} onClick={submitDraft} className="text-button"><Plus /> Create draft</button></>}<div className="section-label"><span>VERSION HISTORY · {promptVersions.length}</span></div>{promptVersions.length === 0 && <p className="muted-copy">No prompt versions yet.</p>}{promptVersions.map((v) => <div key={v.id} className={`version-row ${v.status === 'active' ? 'version-active' : ''}`}><div><strong>v{v.version_number} · {v.status}</strong><small>{v.created_by ?? 'unknown'} · {indiaStamp(v.created_at)}</small><details className="mt-1"><summary className="cursor-pointer text-[11px] text-muted-foreground">Show the prompt</summary><pre className="prompt-text">{v.content}</pre></details></div>{v.status !== 'active' && canEdit && <button className="outline-action" disabled={busy} onClick={() => setActivating(v)}>Review and activate</button>}</div>)}{promptVersions.find((v) => v.status === 'active')?.diff_from_previous && <div className="diff-box"><p className="section-label"><span>DIFF FROM PREVIOUS ACTIVE VERSION</span></p><code>{promptVersions.find((v) => v.status === 'active')?.diff_from_previous}</code></div>}</div>}
    {tab === 'Skills' && <div className="tab-stack"><div className="section-label"><span>GRANTED SKILLS · {agent.skills.length}</span></div>{catalog.error && !catalog.data && <ErrorNotice message={`Could not load the skill catalog: ${catalog.error}`} onRetry={() => void catalog.refresh()} />}<div className="skill-grid">{agent.skills.map((skill) => { const info = catalog.data?.find((c) => c.skill_id === skill); return <span className="skill-chip" key={skill} title={info?.summary}>{skill}{info && skillTags(info).map((tag) => <small key={tag} className="skill-tag">{tag}</small>)}{canEdit && <button disabled={busy} aria-label={`Revoke ${skill}`} onClick={() => run({ skills: skillsAfter(agent.skills, skill, false) })}><X /></button>}</span> })}{agent.skills.length === 0 && <p className="muted-copy">No skills are granted to this agent.</p>}</div>{canEdit && catalog.data && (() => { const options = grantable(catalog.data, agent.skills); return options.length === 0 ? <p className="muted-copy mt-3">Every skill the app ships with is already granted.</p> : <div className="mt-3 flex gap-2"><select aria-label="Skill to grant" value={grantChoice} onChange={(e) => setGrantChoice(e.target.value)} className="min-w-0 flex-1 rounded border border-white/10 bg-black/20 px-2 py-1 text-xs"><option value="">Choose a skill…</option>{options.map((o) => <option key={o.skill_id} value={o.skill_id}>{o.skill_id}{o.working ? '' : ' (placeholder)'}</option>)}</select><button disabled={busy || !grantChoice} onClick={() => { void run({ skills: skillsAfter(agent.skills, grantChoice, true) }); setGrantChoice('') }} className="text-button"><Plus /> Grant skill</button></div> })()}{grantChoice && catalog.data && <p className="muted-copy">{catalog.data.find((c) => c.skill_id === grantChoice)?.summary}</p>}<div className="callout"><LockKeyhole /><span>Skills are a fixed set the app ships with. Every change is made on the configuration version you are looking at and is recorded in the audit trail under your name.</span></div></div>}
    {tab === 'Heartbeat' && <div className="tab-stack"><div className="setting-row"><div><strong>Heartbeat observer</strong><small>Periodic health and signal check</small></div><button disabled={!canEdit || busy} className={`toggle ${heartbeat ? 'toggle-on' : ''}`} onClick={() => { const next = !heartbeat; setHeartbeat(next); void run({ heartbeat_enabled: next }).then((saved) => { if (!saved) setHeartbeat(agent.heartbeat_enabled) }) }} aria-label="Toggle heartbeat"><span /></button></div><div className="callout callout-cyan"><Zap /><span>Heartbeat can only observe and raise alerts — it cannot place, modify, or cancel any order.</span></div></div>}
    {tab === 'Activity' && <div className="tab-stack">
      <div className="section-label"><span>HEARTBEAT SELF-CHECKS · {activity?.heartbeats.length ?? 0}</span></div>
      {activityError && <ErrorNotice message={`Could not load the activity: ${activityError}`} />}
      {!activity && !activityError && <p className="muted-copy">Loading...</p>}
      {activity && activity.heartbeats.length === 0 && <p className="muted-copy">No heartbeat self-checks recorded. {agent.heartbeat_enabled ? 'The scheduler has not run one yet.' : 'Heartbeat is disabled for this agent -- see the Heartbeat tab.'}</p>}
      {activity?.heartbeats.map((h, i) => <div key={i} className="version-row"><div><strong className={h.status === 'alert' ? 'text-rose-300' : ''}>{h.status}</strong><small>{indiaStamp(h.checked_at)}</small></div></div>)}
      <div className="section-label"><span>Decisions for the orchestrator · {activity?.decisions.length ?? 0}</span></div>
      {activity && activity.decisions.length === 0 && <p className="muted-copy">No decision by this agent in the orchestrator&apos;s log in the last week.</p>}
      {activity?.decisions.map((d, i) => <div key={`${d.at}-${i}`} className="version-row"><div><strong>{d.step.replace('_', ' ')}: {d.verdict}{d.symbol ? `, ${d.symbol}` : ''}</strong><small>{d.reason} · {d.mode} · {indiaStamp(d.at)}</small></div></div>)}
    </div>}
    {tab === 'Narration' && <div className="tab-stack">
      {narration.error && !narration.data && <ErrorNotice message={`Could not load the narration: ${narration.error}`} onRetry={() => void narration.refresh()} />}
      {!narration.data && !narration.error && <p className="muted-copy">Loading...</p>}
      {narration.data && <>
        <p className="muted-copy">What {agent.display_name} is doing, as of {indiaStamp(narration.data.as_of)} India time, put in words from what the app recorded. Nothing here is guessed.</p>
        {narrationGroups(narration.data.lines).map((group) => <div key={group.kind}><div className="section-label"><span>{group.label.toUpperCase()}</span></div><ul className="narration-list">{group.lines.map((line) => <li key={line}>{line}</li>)}</ul></div>)}
      </>}
    </div>}
    {tab === 'Enable / Disable' && <div className="tab-stack"><div className="danger-banner"><AlertTriangle /><div><strong>{agent.enabled ? 'Agent is enabled' : 'Agent is disabled'}</strong><small>Changes are recorded in the immutable audit trail.</small></div></div><div className="setting-row"><div><strong>Operational status</strong><small>{!agent.can_disable ? 'Protected system agent' : 'Allow this agent to run tasks'}</small></div><button disabled={!agent.can_disable || !canEdit || busy} className={`toggle ${agent.enabled ? 'toggle-on' : ''}`} onClick={() => run({ enabled: !agent.enabled })} aria-label="Toggle agent status"><span /></button></div>{!agent.can_disable && <div className="callout"><LockKeyhole /><span>Cannot be disabled. {agent.display_name} is required for governance and safety of the trading system.</span></div>}</div>}
  </div>{activating && (
      <ConfirmDialog
        title={`Activate prompt v${activating.version_number}`}
        description={`${agent.display_name} will use this prompt from its next run, in place of the active one. Read it first.`}
        confirmLabel={`Activate v${activating.version_number}`}
        busyLabel="Activating…"
        onConfirm={async () => activate(activating.id)}
        onClose={() => setActivating(null)}
      >
        <pre className="prompt-text">{activating.content}</pre>
      </ConfirmDialog>
    )}</aside>
}

export default function AgentFleetPage() {
  const { role } = useAuth()
  const canEdit = can(role, 'PUT /api/v1/agents/{agent_id}/identity')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [zoom, setZoom] = useState(1)

  const { data: loadedAgents, error: loadError, refresh: reload } = usePolling(getAgents, { intervalMs: 15_000 })
  const agents: AgentSummary[] = useMemo(() => loadedAgents ?? [], [loadedAgents])

  // The first agent is shown until another is chosen.
  const shownId = selectedId ?? agents[0]?.agent_id ?? null

  const filtered = useMemo(() => agents.filter((agent) => agent.display_name.toLowerCase().includes(query.toLowerCase())), [agents, query])
  const selected = agents.find((a) => a.agent_id === shownId) ?? null
  const ceo = agents.find((a) => a.agent_id === 'ceo-agent') ?? agents[0]

  return <><div className="mx-auto flex w-full max-w-[1800px] flex-col gap-5"><header className="fleet-page-header"><div><h1>Agent Fleet</h1><p>The AI agents that work for the orchestrator: what each did today, its settings, prompts and skills. Their words sit beside the decisions; they never decide a trade.</p></div><div className="fleet-header-actions"><div className="search-box"><Search /><input placeholder="Find an agent" value={query} onChange={(e) => setQuery(e.target.value)} /></div></div></header>{loadError && <ErrorNotice message={`Could not load the agents: ${loadError}`} onRetry={() => void reload()} />}<TodaysWork /><div className="fleet-layout"><section className="fleet-canvas"><div className="canvas-toolbar"><span className="live-pill"><span className="status-dot" /> {agents.length ? 'ROSTER LOADED' : 'NO ROSTER LOADED'}</span><div><button onClick={() => setZoom(Math.max(.75, zoom - .1))}>−</button><span>{Math.round(zoom * 100)}%</span><button onClick={() => setZoom(Math.min(1.25, zoom + .1))}>+</button><button onClick={() => setZoom(1)}><RotateCcw /></button></div></div><div className="tree-viewport"><div className="tree-content" style={{ transform: `scale(${zoom})` }}>{ceo && <div className="tree-root"><Node agent={ceo} selected={shownId === ceo.agent_id} onClick={() => setSelectedId(ceo.agent_id)} /></div>}<div className="tree-connector vertical" /><div className="department-row">{departments.map((department) => <div className="department-column" key={department.name}><div className="connector-line" style={{ background: department.color }} /><div className="department-label" style={{ '--dept-color': department.color } as React.CSSProperties}><span>{department.short}</span>{department.name}</div><div className="agent-stack">{filtered.filter((a) => a.department === department.name && a.agent_id !== ceo?.agent_id).map((agent) => <Node key={agent.agent_id} agent={agent} selected={shownId === agent.agent_id} onClick={() => setSelectedId(agent.agent_id)} />)}</div></div>)}</div></div></div><div className="tree-legend">{(['worked', 'idle', 'on-request', 'disabled'] as AgentStatus[]).map((s) => <span key={s}><StatusDot status={s} /> {STATUS_WORDS[s][0].toUpperCase() + STATUS_WORDS[s].slice(1)} ({agents.filter((a) => statusOf(a) === s).length})</span>)}</div></section>{selected && <AgentWorkspace key={selected.agent_id} agent={selected} onClose={() => setSelectedId(null)} canEdit={canEdit} onChanged={reload} />}</div><div className="fleet-footer"><span><Bot /> {agents.length} agents: {agents.filter((a) => statusOf(a) === 'worked').length} worked today, {agents.filter((a) => a.daily_task).length} have a daily task</span><span><ShieldCheck /> Governance policy enforced</span></div></div></>
}
