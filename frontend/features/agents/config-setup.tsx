'use client'

import Link from 'next/link'
import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import {
  type ConfigVersionSummary,
  type GatewayConfigResponse,
  LLM_PROVIDER_LABELS,
  deleteConfigVersion,
  getAgents,
  getGatewayConfig,
  listGatewayConfigVersions,
  putGatewayConfig,
  removeRepeatedConfigVersions,
  rollbackGatewayConfig,
  validateGatewayConfig,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { many, momentShort } from '@/lib/format'
import { type ConfigSummary, editFailure, overrideWords, skillName, versionSourceWords } from '@/lib/gateway-edit'
import { can } from '@/lib/permissions'
import { settingsHref } from '@/lib/settings-view'
import { useQuery } from '@/lib/use-query'

const LOOKS = [{ id: 'words', label: 'In words' }, { id: 'text', label: 'As text' }] as const
const named = (names: Record<string, string>, id: string) => names[id] ?? id.charAt(0).toUpperCase() + id.slice(1)

/** The one file the agents run on: what it says, its text to edit, and the versions kept of it. */
export function ConfigSetup() {
  const { role } = useAuth()
  const canEdit = can(role, 'PUT /api/v1/gateway/config')
  const config = useQuery('gateway-config', getGatewayConfig)
  const versions = useQuery('gateway-versions', listGatewayConfigVersions)
  const [look, setLook] = useState<(typeof LOOKS)[number]['id']>('words')
  const reload = async () => { await Promise.all([config.refresh(), versions.refresh()]) }

  return (
    <>
      <Panel title="The configuration in use" note={config.data?.version_id ? `Version ${config.data.version_id}.` : undefined} actions={<Segments calm label="How to show it" value={look} options={LOOKS} onChange={setLook} />}>
        {config.error && <ErrorNotice message={`Could not load the configuration: ${config.error}`} onRetry={() => void config.refresh()} />}
        {!config.data ? (!config.error && <Empty role="status">Loading…</Empty>)
          : look === 'words' ? <InWords config={config.data.parsed as ConfigSummary} />
            : <AsText key={config.data.version_id} config={config.data} canEdit={canEdit} reload={reload} />}
      </Panel>
      <History versions={versions.data} error={versions.error} current={config.data?.version_id ?? null} canEdit={canEdit} reload={reload} />
    </>
  )
}

function InWords({ config }: { config: ConfigSummary }) {
  const { infra, agents, bindings = [] } = config
  const team = useQuery('agents', getAgents)
  const agentName = (id: string) => team.data?.find((a) => a.agent_id === id)?.display_name ?? named({}, id.replaceAll('-', ' '))
  const own = Object.entries(agents?.entries ?? {})
  const skills = agents?.defaults?.skills ?? []
  const refs = infra?.riskThresholdRefs
  return (
    <div className="cols cols-half config-words">
      <section aria-label="Shared by every agent">
        <h3>Shared by every agent</h3>
        <Pairs>
          <Pair name="AI models, first to last">{(infra?.llmProviders?.order ?? []).map((p) => named(LLM_PROVIDER_LABELS, p)).join(', ') || '—'}</Pair>
          <Pair name="Brokers, first to last">{[infra?.brokerFailover?.primary, infra?.brokerFailover?.fallback].filter(Boolean).map((b) => named({}, b as string)).join(', ') || '—'}</Pair>
          <Pair name="Model, unless it has its own">{agents?.defaults?.model === 'auto' || !agents?.defaults?.model ? 'The first that answers' : agents.defaults.model}</Pair>
          <Pair name="Heartbeat, unless it has its own">{agents?.defaults?.heartbeatEnabled ? 'On' : 'Off'}</Pair>
          <Pair name="Skills to start with">{skills.map(skillName).join(', ') || 'None'}</Pair>
        </Pairs>
        <p className="note">
          Change the order of the models in <Link href={settingsHref('ai-models')}>AI models</Link>.
          {refs?.maxDrawdownPct !== undefined && <> The file also notes the {refs.maxDrawdownPct}% drawdown and {refs.wsLatencyMs ?? '—'} ms feed-delay limits, which are set in <Link href={settingsHref('risk-limits')}>Risk limits</Link>.</>}
        </p>
      </section>
      <section aria-label="Agents with settings of their own">
        <h3>Agents with settings of their own</h3>
        {own.length === 0 ? <Empty>None: every agent runs on the shared settings.</Empty> : (
          <Pairs>{own.map(([id, entry]) => <Pair key={id} name={agentName(id)}>{overrideWords(entry)}</Pair>)}</Pairs>
        )}
        <h3>Who answers which channel</h3>
        {bindings.length === 0 ? <Empty>No agent is tied to a channel.</Empty> : (
          <Pairs>{bindings.map((b, i) => <Pair key={i} name={agentName(b.agentId)}>{named({}, b.match?.channel ?? 'any channel')}, {b.match?.accountId ?? 'any'} account</Pair>)}</Pairs>
        )}
      </section>
    </div>
  )
}

function AsText({ config, canEdit, reload }: { config: GatewayConfigResponse; canEdit: boolean; reload: () => Promise<void> }) {
  const [text, setText] = useState(config.raw_text)
  const [version, setVersion] = useState(config.version_id) // the one the text was read from
  const [problems, setProblems] = useState<string[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function check() {
    setBusy(true)
    setError(null)
    try {
      setProblems((await validateGatewayConfig(text)).errors)
    } catch (err) {
      setError(messageOf(err, 'Could not check it. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    setBusy(true)
    setError(null)
    try {
      if (version === null) return setError('The configuration has not loaded yet, so nothing can be saved.')
      const result = await putGatewayConfig(text, version)
      // A text the app cannot run on is recorded as a rejected version and the file is left as it was.
      if (result.status === 'rejected') {
        setProblems(result.errors)
        setError('That text was not applied: it is not a configuration the app can run on. The file and the running configuration are unchanged.')
        return
      }
      setProblems(null)
      await reload()
    } catch (err) {
      const failure = editFailure(err, 'It was not saved. Try again.')
      setError(failure.message)
      // The editor still holds what was typed over the version it was read from: show the current one.
      if (failure.stale) {
        const now = await getGatewayConfig().catch(() => null)
        if (now) {
          setText(now.raw_text)
          setVersion(now.version_id)
        }
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="bits">
      {error && <ErrorNotice message={error} />}
      <textarea className="ui-input config-text" rows={18} aria-label="The configuration as text" value={text} onChange={(e) => { setText(e.target.value); setProblems(null) }} disabled={!canEdit} spellCheck={false} />
      {canEdit ? (
        <div className="panel-actions">
          <button type="button" className="btn btn-primary" onClick={() => void save()} disabled={busy}>{busy ? 'Working…' : 'Save and apply'}</button>
          <button type="button" className="btn" onClick={() => void check()} disabled={busy}>Check it first</button>
          {problems && <span role="status" className={problems.length ? 'warn' : 'up'}>{problems.length === 0 ? 'Nothing wrong with it.' : `${many(problems.length, 'problem')} found.`}</span>}
        </div>
      ) : <p className="note">Only an administrator can change it.</p>}
      {problems && problems.length > 0 && <ul className="plain-list">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
    </div>
  )
}

function History({ versions, error, current, canEdit, reload }: { versions: ConfigVersionSummary[] | null; error: string | null; current: number | null; canEdit: boolean; reload: () => Promise<void> }) {
  const [asking, setAsking] = useState<{ kind: 'restore' | 'delete'; version: ConfigVersionSummary } | { kind: 'repeats' } | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const list = versions ?? []
  // The version in force stays even when it repeats the one before it, so it is not counted.
  const repeats = list.filter((v) => v.same_as !== null && v.id !== current).length
  const about = (v: ConfigVersionSummary) => `${versionSourceWords(v.source)}, ${momentShort(v.created_at)}`

  return (
    <Panel
      title="Earlier versions"
      note="Every save, agent change, file edit and restore is kept, so an earlier configuration can be put back."
      actions={canEdit && repeats > 0 && <button type="button" className="btn btn-small" onClick={() => setAsking({ kind: 'repeats' })}>Remove repeated copies ({repeats})</button>}
    >
      {error && <ErrorNotice message={`Could not load the versions: ${error}`} onRetry={() => void reload()} />}
      {done && <p role="status" className="saved">{done}</p>}
      {versions && (
        <ScrollBox label="Every earlier version">
          <table className="data-table version-table">
            <thead><tr><th scope="col">Version</th><th scope="col">When</th><th scope="col" className="wide-only">By</th><th scope="col"><span className="sr-only">What can be done</span></th></tr></thead>
            <tbody>
              {list.map((v) => (
                <tr key={v.id}>
                  <th scope="row">v{v.id}</th>
                  <td>{momentShort(v.created_at)}{v.same_as !== null && <small className="cell-note">Same as v{v.same_as}</small>}{v.status === 'rejected' && <small className="cell-note down">Rejected, never applied</small>}</td>
                  <td className="wide-only cap">{versionSourceWords(v.source)}</td>
                  <td>
                    {v.id === current ? <span className="tag tag-small tag-up">In use</span> : canEdit && (
                      <span className="panel-actions">
                        {v.status !== 'rejected' && <button type="button" className="btn btn-small" onClick={() => setAsking({ kind: 'restore', version: v })}>Put back</button>}
                        <button type="button" className="btn btn-small btn-quiet" aria-label={`Delete v${v.id}`} onClick={() => setAsking({ kind: 'delete', version: v })}>Delete</button>
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollBox>
      )}
      {asking?.kind === 'repeats' && (
        <ConfirmDialog
          title={`Remove ${repeats} repeated cop${repeats === 1 ? 'y' : 'ies'}?`}
          description="Each is word for word the same as the version before it, so nothing is lost: the first of each run, every different version and the one in use stay, and can still be put back. The audit log keeps its record of every change."
          confirmLabel={`Remove ${repeats}`}
          busyLabel="Removing…"
          tone="danger"
          onConfirm={async () => { const { removed } = await removeRepeatedConfigVersions(); await reload(); setDone(`Removed ${removed} repeated cop${removed === 1 ? 'y' : 'ies'}.`) }}
          onClose={() => setAsking(null)}
        />
      )}
      {asking?.kind === 'delete' && (
        <ConfirmDialog
          title={`Delete v${asking.version.id}?`}
          description={`v${asking.version.id} (${about(asking.version)}) is removed from the list and can no longer be put back.${asking.version.same_as !== null ? ` It is the same as v${asking.version.same_as}, which stays.` : ''} The audit log keeps its record of it.`}
          confirmLabel={`Delete v${asking.version.id}`}
          busyLabel="Deleting…"
          tone="danger"
          onConfirm={async () => { await deleteConfigVersion(asking.version.id); await reload(); setDone(`Deleted v${asking.version.id}.`) }}
          onClose={() => setAsking(null)}
        />
      )}
      {asking?.kind === 'restore' && (
        <ConfirmDialog
          title={`Put back v${asking.version.id}?`}
          description={`The configuration of v${asking.version.id} (${about(asking.version)}) is applied again as a new version, in place of the one in use. Every agent, channel and model order in it takes effect.`}
          confirmLabel={`Put back v${asking.version.id}`}
          busyLabel="Applying…"
          onConfirm={async () => { await rollbackGatewayConfig(asking.version.id); await reload(); setDone(`v${asking.version.id} is applied again.`) }}
          onClose={() => setAsking(null)}
        />
      )}
    </Panel>
  )
}
