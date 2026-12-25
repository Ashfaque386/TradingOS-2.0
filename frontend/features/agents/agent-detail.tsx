'use client'

import { useState } from 'react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Field } from '@/components/ui/field'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { TabList } from '@/components/ui/tab-list'
import {
  type AgentSettingsPatch,
  type AgentSummary,
  type PromptVersion,
  activatePromptVersion,
  createPromptVersion,
  getAgentActivity,
  getAgentNarration,
  getSkillCatalog,
  listPromptVersions,
  patchAgentSettings,
  putAgentIdentity,
} from '@/lib/api'
import { STATE_WORDS, checksSummary, decisionTitle, stateOf } from '@/lib/agents'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { editFailure, grantable, narrationGroups, savedWords, skillName, skillTags, skillsAfter, withSkillNames } from '@/lib/gateway-edit'
import { useQuery } from '@/lib/use-query'

const TABS = ['Work', 'Skills', 'Prompt', 'Settings'] as const
type Tab = (typeof TABS)[number]

/** Runs a change of this agent's settings on the configuration version the page read. */
type Save = (work: (version: number) => Promise<string>) => Promise<boolean>

export function AgentDetail({ agent, canEdit, onChanged }: { agent: AgentSummary; canEdit: boolean; onChanged: () => void }) {
  const [tab, setTab] = useState<Tab>('Work')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Every change names the config version the page read; the server refuses it (and the page reloads) if
  // the config has changed since. Resolves true when it was saved.
  const save: Save = async (work) => {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      if (agent.config_version_id === null) {
        setError('The configuration has not loaded yet, so nothing can be changed.')
        return false
      }
      setNotice(await work(agent.config_version_id))
      onChanged()
      return true
    } catch (err) {
      const failure = editFailure(err, 'That change was not saved. Try again.')
      setError(failure.message)
      if (failure.stale) onChanged()
      return false
    } finally {
      setBusy(false)
    }
  }
  const change = (patch: AgentSettingsPatch) =>
    save(async (version) => savedWords((await patchAgentSettings(agent.agent_id, patch, version)).changed))

  return (
    <Panel title={agent.display_name} note={`${agent.department}. ${STATE_WORDS[stateOf(agent)]}.`} className="agent-detail">
      <TabList label={`About ${agent.display_name}`} className="panel-tabs">
        {TABS.map((t) => (
          <button key={t} type="button" role="tab" aria-selected={tab === t} tabIndex={tab === t ? 0 : -1} onClick={() => { setTab(t); setError(null); setNotice(null) }}>{t}</button>
        ))}
      </TabList>
      {error && <ErrorNotice message={error} />}
      {notice && <p role="status" className="saved">{notice}</p>}
      {tab === 'Work' && <Work agent={agent} />}
      {tab === 'Skills' && <Skills agent={agent} canEdit={canEdit} busy={busy} onChange={change} />}
      {tab === 'Prompt' && <Prompt agent={agent} canEdit={canEdit} />}
      {tab === 'Settings' && <AgentSettings agent={agent} canEdit={canEdit} busy={busy} onChange={change} save={save} />}
    </Panel>
  )
}

/** What it is there to do, what it did, and whether it is well: from the app's own records, nothing guessed. */
function Work({ agent }: { agent: AgentSummary }) {
  const narration = useQuery(`narration:${agent.agent_id}`, () => getAgentNarration(agent.agent_id), { intervalMs: 60_000 })
  const activity = useQuery(`activity:${agent.agent_id}`, () => getAgentActivity(agent.agent_id), { intervalMs: 60_000 })
  const decisions = activity.data?.decisions ?? []
  const checks = activity.data?.heartbeats ?? []
  return (
    <div className="bits">
      <p className="agent-job">{agent.daily_task ?? 'It has no daily task: it works when a person asks, through the strategy pipeline, the chat or the skill registry.'}</p>
      {!agent.has_data_source && (
        <p className="notice-warn">Nothing has been fetched yet on this agent&apos;s subject. Company results come from NSE for the shares followed, released figures from MOSPI and RBI, and coming dates from Settings. It never makes up a figure.</p>
      )}
      {narration.error && !narration.data && <ErrorNotice message={`Could not load the narration: ${narration.error}`} onRetry={() => void narration.refresh()} />}
      {!narration.data && !narration.error && <Empty role="status">Loading…</Empty>}
      {narration.data && (
        <div className="told">
          {/* its newest decision is said there too: with the list under it, once is enough */}
          {narrationGroups(narration.data.lines).filter((group) => group.kind !== 'work' || decisions.length === 0).map((group) => (
            <section key={group.kind} aria-label={group.label}>
              <h3>{group.label}</h3>
              <ul className="plain-list">{group.lines.map((line) => <li key={line}>{withSkillNames(line)}</li>)}</ul>
            </section>
          ))}
          <p className="note">From the app&apos;s own records, {momentShort(narration.data.as_of)}.</p>
        </div>
      )}
      {activity.error && <ErrorNotice message={`Could not load the activity: ${activity.error}`} onRetry={() => void activity.refresh()} />}
      {activity.data && (
        <>
          <section aria-label="Its decisions this week">
            <h3>Its decisions this week</h3>
            {decisions.length === 0 ? <Empty>None in the desk&apos;s log in the last seven days.</Empty> : (
              <ScrollBox label="Its decisions this week">
                <ol className="trail">
                  {decisions.map((d, i) => (
                    <li key={`${d.at}-${i}`}>
                      <b>{decisionTitle(d.step, d.verdict)}{d.symbol && `, ${d.symbol}`}</b>
                      <time dateTime={d.at}>{momentShort(d.at)}{d.mode !== 'paper' && `, ${d.mode}`}</time>
                      <p>{d.reason}</p>
                    </li>
                  ))}
                </ol>
              </ScrollBox>
            )}
          </section>
          {(checks.length > 0 || agent.heartbeat_enabled) && (
            <section aria-label="Its self-checks">
              <h3>Its self-checks</h3>
              {checks.length === 0 ? <Empty>None yet: the first runs within a few minutes.</Empty> : (
                <>
                  <p className="checks" aria-hidden="true">{[...checks].reverse().map((c, i) => <i key={i} className={c.status === 'alert' ? 'down' : 'up'} />)}</p>
                  <p className="note">{checksSummary(checks)}</p>
                </>
              )}
            </section>
          )}
        </>
      )}
    </div>
  )
}

function Skills({ agent, canEdit, busy, onChange }: { agent: AgentSummary; canEdit: boolean; busy: boolean; onChange: (patch: AgentSettingsPatch) => Promise<boolean> }) {
  const catalog = useQuery('skill-catalog', getSkillCatalog)
  const [choice, setChoice] = useState('')
  const options = catalog.data ? grantable(catalog.data, agent.skills) : []
  const chosen = options.find((o) => o.skill_id === choice)
  return (
    <div className="bits">
      <section aria-label="What it may use">
        <h3>What it may use</h3>
        {catalog.error && !catalog.data && <ErrorNotice message={`Could not load the list of skills: ${catalog.error}`} onRetry={() => void catalog.refresh()} />}
        {agent.skills.length === 0 && <Empty>No skill yet.</Empty>}
        <ul className="skill-list">
          {agent.skills.map((id) => {
            const info = catalog.data?.find((c) => c.skill_id === id)
            return (
              <li key={id}>
                <div>
                  <b>{skillName(id)}</b>
                  {info && skillTags(info).map((tag) => <span key={tag} className="tag tag-small">{tag}</span>)}
                  {info && <p>{info.summary}</p>}
                </div>
                {canEdit && <button type="button" className="btn btn-small" disabled={busy} aria-label={`Take away ${skillName(id)}`} onClick={() => void onChange({ skills: skillsAfter(agent.skills, id, false) })}>Take away</button>}
              </li>
            )
          })}
        </ul>
      </section>
      {canEdit && catalog.data && (
        <section aria-label="Give it another">
          <h3>Give it another</h3>
          {options.length === 0 ? <Empty>It has every skill the app comes with.</Empty> : (
            <form className="fields" onSubmit={(e) => { e.preventDefault(); void onChange({ skills: skillsAfter(agent.skills, choice, true) }); setChoice('') }}>
              <label>Skill to give
                <select className="field-box" value={choice} onChange={(e) => setChoice(e.target.value)}>
                  <option value="">Choose a skill…</option>
                  {options.map((o) => <option key={o.skill_id} value={o.skill_id}>{skillName(o.skill_id)}{o.working ? '' : ' (placeholder)'}</option>)}
                </select>
              </label>
              <button type="submit" className="btn btn-primary" disabled={busy || !choice}>Give the skill</button>
            </form>
          )}
          {chosen && <p className="note">{chosen.summary}</p>}
        </section>
      )}
    </div>
  )
}

function Prompt({ agent, canEdit }: { agent: AgentSummary; canEdit: boolean }) {
  const versions = useQuery(`prompts:${agent.agent_id}`, () => listPromptVersions(agent.agent_id))
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [activating, setActivating] = useState<PromptVersion | null>(null)
  const list = versions.data ?? []
  const active = list.find((v) => v.status === 'active')

  async function create(event: React.FormEvent) {
    event.preventDefault()
    if (!draft.trim()) return
    setBusy(true)
    setError(null)
    try {
      await createPromptVersion(agent.agent_id, draft)
      setDraft('')
      await versions.refresh()
    } catch (err) {
      setError(messageOf(err, 'Could not keep that draft. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="bits">
      <p className="note">The instructions its AI model is given. A new one is kept as a draft and used only once an administrator activates it.</p>
      {versions.error && <ErrorNotice message={`Could not load the prompts: ${versions.error}`} onRetry={() => void versions.refresh()} />}
      {error && <ErrorNotice message={error} />}
      {versions.data && list.length === 0 && <Empty>No version of its own: it runs on the prompt the app comes with.</Empty>}
      {list.length > 0 && (
        <ul className="skill-list">
          {list.map((v) => (
            <li key={v.id}>
              <div>
                <b>Version {v.version_number}</b>
                <span className={`tag tag-small ${v.status === 'active' ? 'tag-up' : ''}`}>{v.status === 'active' ? 'in use' : v.status === 'superseded' ? 'replaced' : 'draft'}</span>
                <p>{v.created_by ?? 'Not recorded'}, {momentShort(v.created_at)}</p>
                <details className="more"><summary>Read it</summary><pre className="prompt">{v.content}</pre></details>
              </div>
              {v.status !== 'active' && canEdit && <button type="button" className="btn btn-small" disabled={busy} onClick={() => setActivating(v)}>Review and activate</button>}
            </li>
          ))}
        </ul>
      )}
      {active?.diff_from_previous && (
        <details className="more"><summary>What changed in the version in use</summary><pre className="prompt">{active.diff_from_previous}</pre></details>
      )}
      {canEdit && (
        <form className="bits" onSubmit={(event) => void create(event)}>
          <Field label="A new version" hint="It is not used until it is activated.">
            {(id) => <textarea id={id} className="ui-input" rows={6} disabled={busy} value={draft} onChange={(e) => setDraft(e.target.value)} />}
          </Field>
          <button type="submit" className="btn" disabled={busy || !draft.trim()}>Keep as a draft</button>
        </form>
      )}
      {activating && (
        <ConfirmDialog
          title={`Activate version ${activating.version_number}?`}
          description={`${agent.display_name} will use this prompt from its next run, in place of the one in use. Read it first.`}
          confirmLabel={`Activate version ${activating.version_number}`}
          busyLabel="Activating…"
          onConfirm={async () => { await activatePromptVersion(agent.agent_id, activating.id); await versions.refresh() }}
          onClose={() => setActivating(null)}
        >
          <pre className="prompt">{activating.content}</pre>
        </ConfirmDialog>
      )}
    </div>
  )
}

const SHOWN_AS = [
  { key: 'name', label: 'Name', hint: 'How it signs what it writes.' },
  { key: 'emoji', label: 'Emoji', hint: 'Shown beside its name.' },
  { key: 'avatar', label: 'Picture address', hint: 'A web address, https://…' },
  { key: 'theme', label: 'Colour', hint: 'For example crimson.' },
  { key: 'voice', label: 'Tone', hint: 'For example formal.' },
] as const
type Identity = Record<(typeof SHOWN_AS)[number]['key'], string>

const identityOf = (a: AgentSummary): Identity => ({ name: a.identity_name, emoji: a.emoji ?? '', avatar: a.avatar ?? '', theme: a.theme ?? '', voice: a.voice ?? '' })

function AgentSettings({ agent, canEdit, busy, onChange, save }: {
  agent: AgentSummary
  canEdit: boolean
  busy: boolean
  onChange: (patch: AgentSettingsPatch) => Promise<boolean>
  save: Save
}) {
  const [form, setForm] = useState<Identity>(() => identityOf(agent))
  // When a reload brings new values the form follows them (adjusted while rendering,
  // https://react.dev/learn/you-might-not-need-an-effect#adjusting-some-state-when-a-prop-changes).
  const kept = JSON.stringify(identityOf(agent))
  const [shown, setShown] = useState(kept)
  if (shown !== kept) {
    setShown(kept)
    setForm(identityOf(agent))
  }

  const saveIdentity = (event: React.FormEvent) => {
    event.preventDefault()
    void save(async (version) => {
      // "" clears a field; leaving one out would keep the old value
      const { name, ...rest } = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v.trim()])) as Identity
      await putAgentIdentity(agent.agent_id, { name: name || undefined, ...rest }, version)
      return 'Saved: identity.'
    })
  }

  return (
    <div className="bits">
      <div className="switch-rows">
        <div>
          <div><b>Switched on</b><small>{agent.can_disable ? 'Off, it does none of its work until it is switched on again.' : 'It cannot be switched off: the trading system’s safety needs it.'}</small></div>
          <Switch label="Switched on" checked={agent.enabled} disabled={!agent.can_disable || !canEdit} busy={busy} onChange={(on) => void onChange({ enabled: on })} />
        </div>
        <div>
          <div><b>Heartbeat</b><small>Every few minutes it checks itself and raises an alert if something is wrong. It cannot place, change or cancel an order.</small></div>
          <Switch label="Heartbeat" checked={agent.heartbeat_enabled} disabled={!canEdit} busy={busy} onChange={(on) => void onChange({ heartbeat_enabled: on })} />
        </div>
      </div>
      <form className="bits" onSubmit={saveIdentity} aria-label="How it is shown">
        <h3>How it is shown</h3>
        <div className="identity">
          {SHOWN_AS.map((f) => (
            <Field key={f.key} label={f.label} hint={f.hint}>
              {(id) => <input id={id} className="ui-input" disabled={!canEdit || busy} value={form[f.key]} onChange={(e) => setForm({ ...form, [f.key]: e.target.value })} />}
            </Field>
          ))}
        </div>
        {canEdit ? <button type="submit" className="btn" disabled={busy || JSON.stringify(form) === kept}>Save identity</button> : <p className="note">Only an administrator can change these settings.</p>}
      </form>
      <section aria-label="What it is built to do">
        <h3>What it is built to do</h3>
        <p className="codes">{agent.capabilities.map((c) => <code key={c}>{c}</code>)}</p>
      </section>
    </div>
  )
}
