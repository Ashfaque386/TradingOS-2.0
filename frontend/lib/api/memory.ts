// The agents' long-term memory.
import { apiDelete, apiGet, apiPost, apiPut } from './client'

// ---- Agent long-term vector memory (docs/phase20-old-vs-new-comparison.md
// item 18) ----
// `available: false` is a normal, honest state (no Qdrant URL, or no model
// that answers) -- `reason` says exactly what is missing, and the operations
// that need memory return 503 with the same reason. When the chosen model does
// not answer, the built-in one is in use and `backup_reason` says why.
export type MemoryKind = 'strategy' | 'news' | 'organization'
export type MemoryCollectionStatus = {
  kind: MemoryKind
  exists: boolean
  count: number
  dimension: number | null
}
export type MemoryStatus = {
  available: boolean
  reason: string | null
  qdrant_configured: boolean
  qdrant_reachable: boolean
  embedding_provider: string | null
  embedding_model: string | null
  chosen_provider: string | null
  chosen_model: string | null
  backup_reason: string | null
  /** The AI that thinks and writes, in words. */
  writes_with: string | null
  kinds: MemoryKind[]
  collections: MemoryCollectionStatus[]
}
export type MemoryHit = {
  id: string
  kind: MemoryKind
  score: number
  text: string
  metadata: Record<string, unknown>
}

// The embedding provider/model, persisted in the database (not .env) so it
// survives restarts and rebuilds. `source` says where the effective value
// comes from: 'database' (saved here), 'environment' (MEMORY_EMBEDDING_*
// defaults) or 'unset'. Credentials are never part of this -- they stay in
// Settings > AI models.
export type MemorySettings = {
  provider: string
  model: string
  source: 'database' | 'environment' | 'unset'
  updated_by: string | null
  updated_at: string | null
  supported_providers: string[]
}

export const getMemorySettings = () => apiGet<MemorySettings>('/api/v1/memory/settings')
export const saveMemorySettings = (provider: string, model: string) =>
  apiPut<MemorySettings>('/api/v1/memory/settings', { provider, model })
export const resetMemorySettings = () => apiDelete<MemorySettings>('/api/v1/memory/settings')

export const getMemoryStatus = () => apiGet<MemoryStatus>('/api/v1/memory/status')

export const queryMemory = (q: string, kind?: MemoryKind, limit = 8) =>
  apiGet<MemoryHit[]>(
    `/api/v1/memory/query?q=${encodeURIComponent(q)}&limit=${limit}${kind ? `&kind=${kind}` : ''}`,
  )

export const rememberMemory = (kind: MemoryKind, text: string) =>
  apiPost<{ id: string; kind: MemoryKind }>(`/api/v1/memory/${kind}`, { text })

export const forgetMemory = (kind: MemoryKind, id: string) =>
  apiDelete<void>(`/api/v1/memory/${kind}/${id}`)
