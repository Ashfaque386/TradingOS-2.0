// The agent config file and its history.
import { apiDelete, apiGet, apiPost, apiPut, onConfigVersion } from './client'

// ---- Agent Gateway config (Settings + Agents > Team enable/disable/skills/heartbeat) ----
export type GatewayConfigResponse = {
  raw_text: string
  parsed: Record<string, unknown>
  version_id: number | null
}
export type ApplyResult = { status: string; version_id: number; errors: string[] }
export type ConfigVersionSummary = {
  id: number
  status: string
  source: string
  created_at: string
  validation_errors: unknown
  // The version it repeats word for word (the first of its run), or null
  same_as: number | null
}

export const getGatewayConfig = () => apiGet<GatewayConfigResponse>('/api/v1/gateway/config')
export const putGatewayConfig = (rawText: string, versionId: number) =>
  apiPut<ApplyResult>('/api/v1/gateway/config', { raw_text: rawText }, onConfigVersion(versionId))
// Replaces the LLM fallback order and nothing else in the config
export const putLlmProviderOrder = (order: string[], versionId: number) =>
  apiPut<ApplyResult>('/api/v1/gateway/llm-provider-order', { order }, onConfigVersion(versionId))
export const validateGatewayConfig = (rawText: string) =>
  apiPost<{ ok: boolean; errors: string[] }>('/api/v1/gateway/config/validate', { raw_text: rawText })
export const listGatewayConfigVersions = () =>
  apiGet<ConfigVersionSummary[]>('/api/v1/gateway/config/versions')
export const rollbackGatewayConfig = (versionId: number) =>
  apiPost<ApplyResult>(`/api/v1/gateway/config/versions/${versionId}/rollback`)
// Deletes every version that repeats the one before it; the version in force always stays
export const removeRepeatedConfigVersions = () =>
  apiPost<{ removed: number }>('/api/v1/gateway/config/versions/remove-repeats')
export const deleteConfigVersion = (versionId: number) =>
  apiDelete<{ removed: number }>(`/api/v1/gateway/config/versions/${versionId}`)
