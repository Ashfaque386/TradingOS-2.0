'use client'

import { FormEvent, useState } from 'react'
import Link from 'next/link'
import { Trash2 } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs, Stat, Stats } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import {
  LLM_PROVIDER_LABELS,
  type LlmProviderName,
  type MemoryHit,
  type MemoryKind,
  type MemorySettings,
  type MemoryStatus,
  forgetMemory,
  getMemorySettings,
  getMemoryStatus,
  queryMemory,
  rememberMemory,
  resetMemorySettings,
  saveMemorySettings,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { can } from '@/lib/permissions'
import { settingsHref } from '@/lib/settings-view'
import { useQuery } from '@/lib/use-query'

const KINDS: { id: MemoryKind; label: string }[] = [
  { id: 'strategy', label: 'Trading lessons' },
  { id: 'news', label: 'News' },
  { id: 'organization', label: 'About the desk' },
]
const kindWords = (kind: MemoryKind) => KINDS.find((k) => k.id === kind)?.label ?? kind

const BUILT_IN = 'built-in'
const BUILT_IN_MODEL = 'bge-small-en-v1.5'
const FINDER_LABELS: Record<string, string> = {
  [BUILT_IN]: 'Built in',
  ollama: 'Ollama',
  custom: 'Your own server',
  'sentence-transformers': 'Inside the app, with an extra package',
}
const finderName = (provider: string) => FINDER_LABELS[provider] ?? LLM_PROVIDER_LABELS[provider as LlmProviderName] ?? provider

const MODEL_HINTS: Record<string, string> = {
  ollama: 'nomic-embed-text',
  openai: 'text-embedding-3-small',
  gemini: 'text-embedding-004',
  custom: 'the name of an embedding model',
  'sentence-transformers': 'all-MiniLM-L6-v2',
}

/** What the agents remember across days: search it, add to it, and choose the model that makes it
 * searchable. When a part it needs is missing the page says which, in the server's own words. */
export function MemoryView() {
  const { role } = useAuth()
  const status = useQuery('memory-status', getMemoryStatus, { intervalMs: 60_000 })
  const settings = useQuery('memory-settings', getMemorySettings)
  const canConfigure = can(role, 'PUT /api/v1/memory/settings')
  const on = status.data?.available === true
  return (
    <div className="view">
      <PageHeader title="Memory">What the agents keep from one day to the next, and look up before a review or a run. It informs their words; it never decides a trade.</PageHeader>
      {status.error && <ErrorNotice message={`Could not read the memory’s state: ${status.error}`} onRetry={() => void status.refresh()} />}
      <div className={canConfigure ? 'cols' : 'stack'}>
        <div className="stack">
          {status.data && <WhoDoesWhat status={status.data} />}
          {!status.data && !status.error && <Empty role="status">Loading…</Empty>}
          {status.data && (on ? <Remembered status={status.data} onChanged={() => void status.refresh()} /> : <Off reason={status.data.reason} />)}
        </div>
        {canConfigure && settings.data && (
          <Embedding key={`${settings.data.provider}/${settings.data.model}/${settings.data.source}`} settings={settings.data} onSaved={async () => { await settings.refresh(); await status.refresh() }} />
        )}
      </div>
    </div>
  )
}

/** Two jobs, two kinds of AI model: the one that writes, and the one that finds similar notes. */
function WhoDoesWhat({ status }: { status: MemoryStatus }) {
  const finder = status.embedding_provider
  return (
    <Panel title="Which AI does what">
      <Pairs label="Which AI does what">
        <Pair name="Thinks and writes">{status.writes_with ?? 'None set up'}</Pair>
        <Pair name="Finds similar notes" tone={status.backup_reason ? 'warn' : ''}>
          {!finder ? 'None' : status.backup_reason ? `Built-in backup (${status.embedding_model})` : `${finderName(finder)} (${status.embedding_model})`}
        </Pair>
      </Pairs>
      {status.backup_reason && (
        <p className="notice-warn" role="status">
          {finderName(status.chosen_provider ?? '')} is not answering, so the built-in model is doing its job. Nothing is lost: it goes back to {finderName(status.chosen_provider ?? '')} when that answers again. <small>{status.backup_reason}</small>
        </p>
      )}
      <p className="note">
        These are two different kinds of model. The first is the first one in <Link href={settingsHref('ai-models')}>AI models</Link>. The second only turns a note into numbers, so notes about the same thing can be found; DeepSeek and Claude do not offer that kind.
      </p>
    </Panel>
  )
}

function Off({ reason }: { reason: string | null }) {
  return (
    <Panel title="Memory is off">
      <div role="status" className="bits">
        <p>The desk trades as usual without it: reviews and runs go on, only without lessons from earlier days to look up.</p>
        {reason && <p className="notice-warn">{reason}</p>}
      </div>
    </Panel>
  )
}

function Remembered({ status, onChanged }: { status: MemoryStatus; onChanged: () => void }) {
  const { role } = useAuth()
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState<MemoryKind | ''>('')
  const [hits, setHits] = useState<MemoryHit[] | null>(null)
  const [busy, setBusy] = useState<'search' | 'add' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [newKind, setNewKind] = useState<MemoryKind>('strategy')
  const [newText, setNewText] = useState('')

  async function attempt(what: 'search' | 'add', run: () => Promise<void>, failed: string) {
    setBusy(what)
    setError(null)
    try {
      await run()
    } catch (err) {
      setError(messageOf(err, failed))
    } finally {
      setBusy(null)
    }
  }
  const search = (event: FormEvent) => {
    event.preventDefault()
    void attempt('search', async () => setHits(await queryMemory(query.trim(), kind || undefined)), 'The search did not work. Try again.')
  }
  const add = (event: FormEvent) => {
    event.preventDefault()
    void attempt('add', async () => { await rememberMemory(newKind, newText.trim()); setNewText(''); onChanged() }, 'The note was not kept. Try again.')
  }
  const forget = (hit: MemoryHit) =>
    attempt('add', async () => { await forgetMemory(hit.kind, hit.id); setHits((now) => now?.filter((h) => h.id !== hit.id) ?? now); onChanged() }, 'The memory was not deleted. Try again.')

  return (
    <>
      <Panel title="What they remember">
        <Stats label="Memories kept">
          {status.collections.map((c) => <Stat key={c.kind} label={kindWords(c.kind)}>{c.count.toLocaleString('en-IN')}</Stat>)}
        </Stats>
        <form className="fields memory-search" onSubmit={search}>
          <label className="grow">Search the memory
            <input className="field-box" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Trades that failed in a sideways market" />
          </label>
          <label>Kind
            <select className="field-box" value={kind} onChange={(e) => setKind(e.target.value as MemoryKind | '')}>
              <option value="">Any</option>
              {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
            </select>
          </label>
          <button type="submit" className="btn btn-primary" disabled={busy !== null || !query.trim()}>{busy === 'search' ? 'Searching…' : 'Search'}</button>
        </form>
        {error && <ErrorNotice message={error} />}
        {hits === null ? <Empty>Search to see the closest memories.</Empty> : hits.length === 0 ? <Empty role="status">Nothing remembered is close to that yet.</Empty> : (
          <ScrollBox label="The closest memories">
            <ul className="skill-list">
              {hits.map((hit) => (
                <li key={hit.id} data-memory-kind={hit.kind}>
                  <div><p>{hit.text}</p><small>{kindWords(hit.kind)}, {Math.round(hit.score * 100)}% alike{typeof hit.metadata.event === 'string' && `, ${hit.metadata.event}`}</small></div>
                  {can(role, 'DELETE /api/v1/memory/{kind}/{memory_id}') && <button type="button" className="icon-btn" aria-label="Delete this memory" title="Delete this memory" disabled={busy !== null} onClick={() => void forget(hit)}><Trash2 aria-hidden="true" /></button>}
                </li>
              ))}
            </ul>
          </ScrollBox>
        )}
      </Panel>
      {can(role, 'POST /api/v1/memory/{kind}') && (
        <Panel title="Tell them something" note="A note they will find when it is close to what they are working on.">
          <form className="fields" onSubmit={add}>
            <label className="grow">Note
              <input className="field-box" value={newText} onChange={(e) => setNewText(e.target.value)} />
            </label>
            <label>Kind of note
              <select className="field-box" value={newKind} onChange={(e) => setNewKind(e.target.value as MemoryKind)}>
                {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
              </select>
            </label>
            <button type="submit" className="btn" disabled={busy !== null || !newText.trim()}>{busy === 'add' ? 'Saving…' : 'Remember it'}</button>
          </form>
        </Panel>
      )}
    </>
  )
}

function Embedding({ settings, onSaved }: { settings: MemorySettings; onSaved: () => Promise<void> }) {
  const [provider, setProvider] = useState(settings.provider || BUILT_IN)
  const [model, setModel] = useState(settings.model)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function attempt(run: () => Promise<unknown>, failed: string) {
    setBusy(true)
    setError(null)
    try {
      await run()
      await onSaved()
    } catch (err) {
      setError(messageOf(err, failed))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="The model that finds similar notes" note="When the one chosen here does not answer, the built-in one takes over by itself.">
      <form className="bits" aria-label="Memory settings" onSubmit={(e) => { e.preventDefault(); void attempt(() => saveMemorySettings(provider, provider === BUILT_IN ? BUILT_IN_MODEL : model.trim()), 'That was not saved. Try again.') }}>
        <div className="field-pair">
          <label>Provider
            <select className="field-box" value={provider} onChange={(e) => { setProvider(e.target.value); if (model === BUILT_IN_MODEL) setModel('') }}>
              {settings.supported_providers.map((p) => <option key={p} value={p}>{finderName(p)}</option>)}
            </select>
          </label>
          <label>Model
            <input className="field-box" value={provider === BUILT_IN ? BUILT_IN_MODEL : model} readOnly={provider === BUILT_IN} onChange={(e) => setModel(e.target.value)} placeholder={MODEL_HINTS[provider] ?? ''} />
          </label>
        </div>
        <p className="note">
          {provider === BUILT_IN ? 'It is part of the app: no other program, no key and no internet.' : provider === 'sentence-transformers'
            ? 'It runs inside the app itself: the image needs the local-embeddings extra, and the first use downloads the model.'
            : <>Its key or address is the one in <Link href={settingsHref('ai-models')}>AI models</Link>.</>}
        </p>
        {error && <ErrorNotice message={error} />}
        <div className="panel-actions">
          <button type="submit" className="btn" disabled={busy || (provider !== BUILT_IN && !model.trim())}>{busy ? 'Saving…' : 'Save'}</button>
          {settings.source === 'database' && <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void attempt(resetMemorySettings, 'That was not reset. Try again.')}>Go back to the default</button>}
        </div>
        <p className="note">{settings.source === 'database' ? `Saved by ${settings.updated_by ?? 'an administrator'}.` : settings.source === 'environment' ? 'This is the default the app was started with.' : 'Nothing is chosen, so the built-in one is used.'}</p>
      </form>
    </Panel>
  )
}
