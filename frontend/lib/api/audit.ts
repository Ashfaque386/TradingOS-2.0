// The audit log.
import { apiGet, apiGetPage, apiPost, downloadAuthenticated } from './client'

// ---- Audit log ----
export type AuditLogEntry = {
  id: string
  sequence: number
  previous_hash: string
  hash: string
  actor: string
  action: string
  entity_type: string | null
  entity_id: string | null
  details: Record<string, unknown> | null
  correlation_id: string | null
  created_at: string
}

export type AuditChainVerifyResult = {
  diverged: boolean
  archive_internally_valid: boolean
  live_db_matches_archive: boolean
  first_diverged_sequence: number | null
  reason: string | null
  entries_checked_in_db_chain: number
  db_chain_valid: boolean
  db_chain_reason: string | null
}

/** What narrows the log; each field is optional and they combine. `since` and `until` are ISO times. */
export type AuditQuery = {
  entityType?: string
  entityId?: string
  actor?: string
  action?: string
  search?: string
  since?: string
  until?: string
}

function auditQueryString(query: AuditQuery): URLSearchParams {
  const params = new URLSearchParams()
  if (query.entityType) params.set('entity_type', query.entityType)
  if (query.entityId) params.set('entity_id', query.entityId)
  if (query.actor) params.set('actor', query.actor)
  if (query.action) params.set('action', query.action)
  if (query.search) params.set('search', query.search)
  if (query.since) params.set('since', query.since)
  if (query.until) params.set('until', query.until)
  return params
}

export const listAuditEntries = (query: AuditQuery & { limit?: number; offset?: number } = {}) => {
  const params = auditQueryString(query)
  params.set('limit', String(query.limit ?? 100))
  params.set('offset', String(query.offset ?? 0))
  return apiGetPage<AuditLogEntry>(`/api/v1/audit/entries?${params.toString()}`)
}

/** The values the log's filters can be set to; `truncated` when a list was cut at the server's limit. */
export type AuditFacets = { actors: string[]; entity_types: string[]; actions: string[]; truncated: boolean }
export const getAuditFacets = () => apiGet<AuditFacets>('/api/v1/audit/facets')

/** Everything recorded about one entity, oldest first. 404 when nothing was. */
export type AuditTrace = { entity_id: string; entry_count: number; entries: AuditLogEntry[] }
export const getAuditTrace = (entityId: string) =>
  apiGet<AuditTrace>(`/api/v1/audit/trades/${encodeURIComponent(entityId)}/trace`)

/** What one actor has done: counts per action and when they were first and last seen. 404 when nothing. */
export type AuditActorSummary = {
  actor: string
  action_count: number
  first_seen: string | null
  last_seen: string | null
  actions: Record<string, number>
}
export const getAuditActorSummary = (actor: string) =>
  apiGet<AuditActorSummary>(`/api/v1/audit/actors/${encodeURIComponent(actor)}/summary`)

export const verifyAuditChain = () => apiPost<AuditChainVerifyResult>('/api/v1/audit/verify')

/** The log as a file; with a query, only the entries it matches (what the page is showing). */
export const downloadAuditExport = (format: 'csv' | 'ndjson', query: AuditQuery = {}) => {
  const params = auditQueryString(query)
  params.set('format', format)
  return downloadAuthenticated(`/api/v1/audit/export?${params.toString()}`, `audit_log_export.${format === 'ndjson' ? 'ndjson' : 'csv'}`)
}
