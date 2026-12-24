'use client'

import { FormEvent, useCallback, useEffect, useState } from 'react'
import { AlertCircle, Brain, Plus, RefreshCw, Search, Trash2 } from 'lucide-react'
import {
  type MemoryHit,
  type MemoryKind,
  type MemorySettings,
  type MemoryStatus,
  ApiError,
  forgetMemory,
  getMemorySettings,
  getMemoryStatus,
  queryMemory,
  rememberMemory,
  resetMemorySettings,
  saveMemorySettings,
} from '@/lib/api'

// Agent long-term vector memory (backlog item 18). What the pipeline recalls
// into its prompts before a run, and records after it (only generated code that
// failed validation or its sandbox run -- never a placeholder step's result), is
// browsable and editable here. When no Qdrant server or embedding provider
// is configured the panel says exactly what is missing, taken straight from
// the backend's status -- nothing is simulated.

const KINDS: MemoryKind[] = ['strategy', 'news', 'organization']

const errorText = (err: unknown, fallback: string) => (err instanceof ApiError ? err.message : fallback)

const MODEL_HINTS: Record<string, string> = {
  ollama: 'nomic-embed-text',
  openai: 'text-embedding-3-small',
  gemini: 'text-embedding-004',
  custom: 'embedding model name',
  'sentence-transformers': 'all-MiniLM-L6-v2',
}

export function AgentMemoryPanel({
  canWrite,
  canDelete,
  canConfigure,
}: {
  canWrite: boolean
  canDelete: boolean
  canConfigure: boolean
}) {
  const [status, setStatus] = useState<MemoryStatus | null>(null)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [queryKind, setQueryKind] = useState<MemoryKind | ''>('')
  const [hits, setHits] = useState<MemoryHit[] | null>(null)
  const [searching, setSearching] = useState(false)
  const [newKind, setNewKind] = useState<MemoryKind>('strategy')
  const [newText, setNewText] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [settings, setSettings] = useState<MemorySettings | null>(null)
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [savingSettings, setSavingSettings] = useState(false)

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await getMemoryStatus())
      setStatusError(null)
    } catch (err) {
      setStatusError(errorText(err, 'Could not read memory status'))
    }
  }, [])

  const applySettings = useCallback((s: MemorySettings) => {
    setSettings(s)
    setProvider(s.provider || s.supported_providers[0] || '')
    setModel(s.model)
  }, [])

  useEffect(() => {
    // Tasks the effect starts: state is set only once each answer arrives.
    void (async () => {
      await refreshStatus()
    })()
    getMemorySettings()
      .then(applySettings)
      .catch(() => {
        // the status line still reports availability
      })
  }, [refreshStatus, applySettings])

  async function handleSaveSettings(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!provider || !model.trim()) return
    setSavingSettings(true)
    setError(null)
    try {
      applySettings(await saveMemorySettings(provider, model.trim()))
      await refreshStatus()
    } catch (err) {
      setError(errorText(err, 'Could not save the memory settings'))
    } finally {
      setSavingSettings(false)
    }
  }

  async function handleResetSettings() {
    setError(null)
    try {
      applySettings(await resetMemorySettings())
      await refreshStatus()
    } catch (err) {
      setError(errorText(err, 'Could not reset the memory settings'))
    }
  }

  async function runSearch(text: string) {
    setSearching(true)
    setError(null)
    try {
      setHits(await queryMemory(text, queryKind || undefined))
    } catch (err) {
      setHits(null)
      setError(errorText(err, 'Search failed'))
    } finally {
      setSearching(false)
    }
  }

  function handleSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (query.trim()) void runSearch(query.trim())
  }

  async function handleRemember(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!newText.trim()) return
    setSaving(true)
    setError(null)
    try {
      await rememberMemory(newKind, newText.trim())
      setNewText('')
      await refreshStatus()
    } catch (err) {
      setError(errorText(err, 'Could not save the memory'))
    } finally {
      setSaving(false)
    }
  }

  async function handleForget(hit: MemoryHit) {
    setError(null)
    try {
      await forgetMemory(hit.kind, hit.id)
      setHits((prev) => (prev ? prev.filter((h) => h.id !== hit.id) : prev))
      await refreshStatus()
    } catch (err) {
      setError(errorText(err, 'Could not delete the memory'))
    }
  }

  const available = status?.available === true

  return (
    <section className="pulse-panel flex flex-col overflow-hidden" aria-label="Agent memory">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line p-4">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold">
            <Brain className="size-4 text-accent" aria-hidden="true" />
            Agent memory
            {status && <span className="text-xs font-normal text-ink-2">{available ? 'Online' : 'Unavailable'}</span>}
          </h2>
          <p className="mt-1 text-xs text-ink-2">
            {available
              ? `Lessons the pipeline recalls before a run and records after it · ${status?.embedding_provider} / ${status?.embedding_model}`
              : 'Vector memory the agents recall from and write to across runs'}
          </p>
        </div>
        <button type="button" onClick={() => void refreshStatus()} className="button-secondary" aria-label="Refresh memory status">
          <RefreshCw className="size-3" />
        </button>
      </div>

      {statusError && <p className="px-4 pt-3 text-xs text-down">{statusError}</p>}

      {status && !available && (
        <div className="m-4 flex items-start gap-2 rounded-xl border border-warn/30 bg-warn/10 p-3 text-xs text-warn" role="status">
          <AlertCircle className="mt-0.5 size-4 shrink-0" />
          <div>
            <p>Memory is not available. Pipeline runs proceed without recalled lessons.</p>
            <p className="mt-1 text-xs text-warn">{status.reason}</p>
          </div>
        </div>
      )}

      {canConfigure && settings && (
        <form onSubmit={handleSaveSettings} className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3" aria-label="Memory embedding settings">
          <span className="text-xs text-ink-2">Embeddings</span>
          <select
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
            aria-label="Embedding provider"
            className="rounded-md border border-line bg-transparent px-2 py-1 text-xs"
          >
            {settings.supported_providers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <input
            value={model}
            onChange={(e) => setModel(e.target.value)}
            placeholder={`e.g. ${MODEL_HINTS[provider] ?? 'an embedding model'}`}
            aria-label="Embedding model"
            className="min-w-0 flex-1 rounded-lg border bg-transparent px-2 py-1 text-sm text-ink outline-none focus-visible:border-[var(--accent)] placeholder:text-ink-2"
          />
          <button type="submit" disabled={savingSettings || !provider || !model.trim()} className="button-primary">
            {savingSettings ? <RefreshCw className="size-3 animate-spin" /> : null}
            Save
          </button>
          {settings.source === 'database' && (
            <button type="button" onClick={() => void handleResetSettings()} className="button-secondary">
              Reset
            </button>
          )}
          <p className="basis-full text-xs text-ink-2">
            {settings.source === 'database'
              ? `Saved by ${settings.updated_by ?? 'an operator'} — persists across restarts. `
              : settings.source === 'environment'
                ? 'Using the MEMORY_EMBEDDING_* environment defaults — save to override. '
                : 'Nothing chosen yet. '}
            {provider === 'sentence-transformers'
              ? 'Runs inside the backend itself: needs the local-embeddings extra in the image, and the first use downloads the model.'
              : 'The provider’s key or base URL comes from Settings → LLM providers.'}
          </p>
        </form>
      )}

      {available && (
        <>
          <div className="flex flex-wrap gap-2 border-b border-line px-4 py-3 text-xs" aria-label="Memory collections">
            {status?.collections.map((c) => (
              <span key={c.kind} className="rounded-md border border-line px-2 py-1 text-ink-2">
                {c.kind} <span className="text-ink">{c.count}</span>
                {c.dimension ? ` · ${c.dimension}d` : ''}
              </span>
            ))}
          </div>

          <form onSubmit={handleSearch} className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
            <Search className="size-4 shrink-0 text-accent" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search what the agents remember..."
              aria-label="Memory search"
              className="min-w-0 flex-1 rounded-lg border bg-transparent px-2 py-1 text-sm text-ink outline-none focus-visible:border-[var(--accent)] placeholder:text-ink-2"
            />
            <select
              value={queryKind}
              onChange={(e) => setQueryKind(e.target.value as MemoryKind | '')}
              aria-label="Memory kind filter"
              className="rounded-md border border-line bg-transparent px-2 py-1 text-xs"
            >
              <option value="">all kinds</option>
              {KINDS.map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </select>
            <button type="submit" disabled={searching || !query.trim()} className="button-primary">
              {searching ? <RefreshCw className="size-3 animate-spin" /> : <Search className="size-3" />}
              Search
            </button>
          </form>

          {canWrite && (
            <form onSubmit={handleRemember} className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
              <Plus className="size-4 shrink-0 text-accent" />
              <input
                value={newText}
                onChange={(e) => setNewText(e.target.value)}
                placeholder="Add a note for the agents to remember..."
                aria-label="New memory"
                className="min-w-0 flex-1 rounded-lg border bg-transparent px-2 py-1 text-sm text-ink outline-none focus-visible:border-[var(--accent)] placeholder:text-ink-2"
              />
              <select
                value={newKind}
                onChange={(e) => setNewKind(e.target.value as MemoryKind)}
                aria-label="New memory kind"
                className="rounded-md border border-line bg-transparent px-2 py-1 text-xs"
              >
                {KINDS.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
              <button type="submit" disabled={saving || !newText.trim()} className="button-primary">
                {saving ? <RefreshCw className="size-3 animate-spin" /> : <Plus className="size-3" />}
                Remember
              </button>
            </form>
          )}

          {error && <p className="px-4 pt-3 text-xs text-down">{error}</p>}

          <div className="max-h-[260px] overflow-y-auto" aria-label="Memory results">
            {hits === null && <div className="p-4 text-xs text-ink-2">Search to see the closest memories.</div>}
            {hits?.length === 0 && <div className="p-4 text-xs text-ink-2">Nothing remembered that is close to that yet.</div>}
            {hits?.map((hit) => (
              <div key={hit.id} className="flex items-start gap-3 border-b border-line px-4 py-2.5" data-memory-kind={hit.kind}>
                <div className="min-w-0 flex-1">
                  <p className="text-xs text-ink">{hit.text}</p>
                  <p className="mt-0.5 text-xs text-ink-2">
                    {hit.kind} · similarity {hit.score.toFixed(2)}
                    {typeof hit.metadata.event === 'string' ? ` · ${hit.metadata.event}` : ''}
                  </p>
                </div>
                {canDelete && (
                  <button type="button" onClick={() => void handleForget(hit)} className="button-secondary" aria-label="Delete memory">
                    <Trash2 className="size-3" />
                  </button>
                )}
              </div>
            ))}
          </div>
        </>
      )}
    </section>
  )
}
