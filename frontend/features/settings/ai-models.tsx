'use client'

import { useState } from 'react'
import { ArrowDown, ArrowUp, GripVertical } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { OutcomeLine, TextBox, useWork } from '@/features/settings/parts'
import {
  LLM_PROVIDERS,
  LLM_PROVIDER_LABELS,
  type LlmProviderModel,
  type LlmProviderName,
  type LlmProviderStatus,
  deleteLlmProviderCredentials,
  getGatewayConfig,
  listLlmProviderModels,
  listLlmProviderStatus,
  putLlmProviderOrder,
  setLlmProviderDefaultModel,
  testLlmProvider,
  writeLlmProviderCredentials,
} from '@/lib/api'
import { editFailure } from '@/lib/gateway-edit'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

// The order and the configuration version it was read on are one thing: every change is sent on that
// version, so a change made elsewhere meanwhile is refused instead of overwritten.
type Providers = { statuses: LlmProviderStatus[]; order: string[]; version: number | null }

async function readProviders(): Promise<Providers> {
  const [statuses, config] = await Promise.all([listLlmProviderStatus(), getGatewayConfig()])
  const infra = config.parsed.infra as { llmProviders?: { order?: string[] } } | undefined
  return { statuses, order: infra?.llmProviders?.order ?? [], version: config.version_id }
}

const LOCAL: readonly string[] = ['ollama', 'custom']
/** No model of theirs suits everyone, so an agent cannot use them until one is picked. */
const NEEDS_A_MODEL: readonly string[] = ['ollama', 'custom', 'huggingface']
const PORT: Record<string, string> = { ollama: '11434', custom: '8080' }

const nameOf = (id: string) => LLM_PROVIDER_LABELS[id as LlmProviderName] ?? id
const modelOf = (status: LlmProviderStatus | undefined) => status?.default_model ?? status?.builtin_default_model ?? null
const problemOf = (status: LlmProviderStatus | undefined): string | null =>
  !status?.configured ? `No ${LOCAL.includes(status?.provider ?? '') ? 'address' : 'key'}, so it is passed over` : !modelOf(status) && NEEDS_A_MODEL.includes(status.provider) ? 'No model picked, so it is passed over' : null

/** The AI providers: which is asked first, and the key and model of each. */
export function AiModels() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/llm-providers/{provider}')
  const { data, error, refresh } = useQuery('ai-models', readProviders)

  if (!data) return error ? <ErrorNotice message={`Could not read the AI models: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Loading the AI models…</Empty>

  async function changeOrder(next: string[]) {
    if (data!.version === null) throw new Error('The configuration has not loaded yet.')
    await putLlmProviderOrder(next, data!.version)
  }
  const statusOf = (id: string): LlmProviderStatus => data.statuses.find((s) => s.provider === id) ?? { provider: id, configured: false, base_url: null, in_fallback_order: data.order.includes(id) }
  const ready = LLM_PROVIDERS.filter((id) => statusOf(id).configured)

  return (
    <>
      <Order order={data.order} statusOf={statusOf} canEdit={canEdit} onChange={changeOrder} onChanged={refresh} />
      <Panel title="Providers" note="Open one to add its key, pick its model or try it. A key is kept encrypted and never shown again.">
        <ul className="set-folds">
          {[...ready, ...LLM_PROVIDERS.filter((id) => !ready.includes(id))].map((id) => (
            <Provider key={id} status={statusOf(id)} order={data.order} canEdit={canEdit} onOrder={changeOrder} onChanged={refresh} />
          ))}
        </ul>
      </Panel>
    </>
  )
}

/** Who is asked first, then next: drag a row, or use its arrows. */
function Order({ order, statusOf, canEdit, onChange, onChanged }: { order: string[]; statusOf: (id: string) => LlmProviderStatus; canEdit: boolean; onChange: (next: string[]) => Promise<void>; onChanged: () => Promise<void> }) {
  const [dragged, setDragged] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function move(from: number, to: number) {
    if (from === to || to < 0 || to >= order.length) return
    const next = order.filter((_, i) => i !== from)
    next.splice(to, 0, order[from])
    setBusy(true)
    setError(null)
    try {
      await onChange(next)
    } catch (err) {
      setError(editFailure(err, 'The order was not saved.').message)
    } finally {
      await onChanged()
      setBusy(false)
    }
  }

  return (
    <Panel title="Which is asked first" note={`When one does not answer, the next is asked.${canEdit ? ' Drag a row to move it.' : ''}`}>
      {error && <p className="notice-error" role="alert">{error}</p>}
      {order.length === 0 ? (
        <Empty>None is in use yet. Open a provider below and add its key.</Empty>
      ) : (
        <ol className="set-order">
          {order.map((id, i) => {
            const status = statusOf(id)
            const problem = problemOf(status)
            return (
              <li
                key={id}
                data-testid="model-order-row"
                data-dragged={dragged === i || undefined}
                draggable={canEdit && !busy}
                onDragStart={() => setDragged(i)}
                onDragEnd={() => setDragged(null)}
                onDragOver={(event) => event.preventDefault()}
                onDrop={() => {
                  if (dragged !== null) void move(dragged, i)
                  setDragged(null)
                }}
              >
                {canEdit && <GripVertical aria-hidden="true" />}
                <span className="set-rank" aria-hidden="true">{i + 1}</span>
                <span className="set-order-name">
                  <b>{nameOf(id)}</b>
                  {problem ? <small className="warn">{problem}</small> : <small>{modelOf(status)}</small>}
                </span>
                {canEdit && (
                  <span className="set-order-moves">
                    <button type="button" className="icon-btn" disabled={busy || i === 0} onClick={() => void move(i, i - 1)} aria-label={`Move ${nameOf(id)} up`}><ArrowUp aria-hidden="true" /></button>
                    <button type="button" className="icon-btn" disabled={busy || i === order.length - 1} onClick={() => void move(i, i + 1)} aria-label={`Move ${nameOf(id)} down`}><ArrowDown aria-hidden="true" /></button>
                  </span>
                )}
              </li>
            )
          })}
        </ol>
      )}
    </Panel>
  )
}

function Provider({ status, order, canEdit, onOrder, onChanged }: { status: LlmProviderStatus; order: string[]; canEdit: boolean; onOrder: (next: string[]) => Promise<void>; onChanged: () => Promise<void> }) {
  const id = status.provider
  const name = nameOf(id)
  const local = LOCAL.includes(id)
  const used = order.includes(id)
  const model = modelOf(status)
  const [secret, setSecret] = useState('')
  const [address, setAddress] = useState(status.base_url ?? '')
  const [models, setModels] = useState<LlmProviderModel[] | null>(null)
  const [picked, setPicked] = useState('')
  const [removing, setRemoving] = useState(false)
  const { busy, outcome, run } = useWork()

  // A change to the order may lose a race with another editor: it says so, and shows what is there now.
  async function change(work: () => Promise<string | void>, failure: string) {
    if (!(await run(work, failure, (err) => editFailure(err, failure).message))) await onChanged()
  }
  const setUsed = async (use: boolean) => {
    if (order.includes(id) !== use) await onOrder(use ? [...order, id] : order.filter((p) => p !== id))
  }

  const saveKey = () =>
    change(async () => {
      await writeLlmProviderCredentials(id, local ? undefined : secret || undefined, address || undefined)
      setSecret('')
      if (!status.configured) await setUsed(true) // a new one joins the end of the order
      await onChanged()
      return 'Saved.'
    }, 'That was not saved.')
  const listModels = () =>
    run(async () => {
      const answer = await listLlmProviderModels(id)
      setModels(answer.models)
      setPicked((answer.models.find((m) => m.id === model) ?? answer.models[0])?.id ?? '')
    }, `${name} did not list its models.`)
  const pickModel = (next: string | null) =>
    run(async () => {
      await setLlmProviderDefaultModel(id, next)
      await onChanged()
      return next ? `Agents now use ${next}.` : 'Back to the usual model.'
    }, 'The model was not saved.')
  const test = () =>
    run(async () => {
      const answer = await testLlmProvider(id, picked || undefined)
      return { ok: answer.ok, text: answer.detail }
    }, `${name} did not answer.`)

  return (
    <li>
      <details className="set-fold" data-testid={`provider-${id}`}>
        <summary>
          <b>{name}</b>
          <span>{!status.configured ? (local ? 'No address' : 'No key') : used ? (model ?? 'No model picked') : 'Has a key, not used'}</span>
          <span className={`tag tag-small ${status.configured && used ? 'tag-up' : ''}`}>{status.configured && used ? 'In use' : status.configured ? 'Off' : 'Not set up'}</span>
        </summary>
        <div className="bits">
          {canEdit && status.configured && (
            <div className="set-line">
              <span>Use {name}</span>
              <Switch label={`Use ${name}`} checked={used} busy={busy} onChange={(use) => void change(async () => { await setUsed(use); await onChanged() }, 'That was not saved.')} />
            </div>
          )}
          {canEdit && (local ? (
            <TextBox label="Address" value={address} onChange={setAddress} disabled={busy} placeholder={`http://host.docker.internal:${PORT[id]}`} hint={`For one on this computer, use host.docker.internal: inside the app’s container, localhost is the container itself.`} />
          ) : (
            <TextBox secret label={id === 'huggingface' ? 'Access token' : 'API key'} value={secret} onChange={setSecret} disabled={busy} placeholder={status.configured ? 'Saved. Type a new one to replace it' : undefined} hint={id === 'huggingface' ? 'A fine-grained token with the “Make calls to Inference Providers” permission.' : undefined} />
          ))}
          {canEdit && (
            <div className="set-actions">
              <button type="button" className="btn" disabled={busy || (local ? !address : !secret)} onClick={() => void saveKey()}>Save</button>
              {status.configured && <button type="button" className="btn" disabled={busy || !(picked || model)} onClick={() => void test()}>Ask it something</button>}
              {status.configured && <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setRemoving(true)}>Remove</button>}
            </div>
          )}
          <div className="set-box">
            <span className="set-box-label">Model</span>
            <p>{status.default_model ?? (status.builtin_default_model ? `${status.builtin_default_model}, its usual one` : 'None picked. Agents pass this provider over until one is.')}</p>
            {canEdit && status.configured && (
              <div className="set-actions">
                {models && models.length > 0 ? (
                  <>
                    <select className="field-box" value={picked} onChange={(event) => setPicked(event.target.value)} aria-label={`${name}’s model`}>
                      {models.map((m) => <option key={m.id} value={m.id}>{m.label ?? m.id}</option>)}
                    </select>
                    <button type="button" className="btn" disabled={busy || !picked || picked === status.default_model} onClick={() => void pickModel(picked)}>Use this one</button>
                  </>
                ) : (
                  <button type="button" className="btn" disabled={busy} onClick={() => void listModels()}>Choose another</button>
                )}
                {status.default_model && status.builtin_default_model && <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void pickModel(null)}>Go back to its usual one</button>}
              </div>
            )}
          </div>
          <OutcomeLine outcome={outcome} />
        </div>
      </details>
      {removing && (
        <ConfirmDialog
          title={`Remove ${name}’s key?`}
          description={`${name} leaves the order and its saved key or address is deleted. Agents stop using it from their next question, and the key cannot be read back.`}
          tone="danger"
          confirmLabel="Remove"
          busyLabel="Removing…"
          onConfirm={async () => {
            await setUsed(false) // first: if that is refused (it is the last one), the key is still there
            await deleteLlmProviderCredentials(id)
            await onChanged()
          }}
          onClose={() => setRemoving(false)}
        />
      )}
    </li>
  )
}
