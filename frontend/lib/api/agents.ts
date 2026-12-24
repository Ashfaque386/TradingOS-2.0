// The agents: who they are, what they may use, what they did.
import { apiGet, apiPatch, apiPost, apiPut, onConfigVersion } from './client'
import type { ApplyResult } from './gateway'

// ---- Agents (src/gateway/roster.py's fixed 24-agent roster) ----
export type AgentSummary = {
  agent_id: string
  display_name: string
  department: string
  can_disable: boolean
  enabled: boolean
  capabilities: string[]
  skills: string[]
  heartbeat_enabled: boolean
  identity_name: string
  emoji: string | null
  avatar: string | null
  theme: string | null
  voice: string | null
  // Phase 19 (docs/phase19-audit.md §3.2): false only for the 3 agents
  // whose subject matter (fundamentals, valuation, macro/economic
  // calendar) has no real backing data source anywhere in this codebase.
  has_data_source: boolean
  // What it does for the desk on a trading day; null: it works only when a person asks
  daily_task: string | null
  // Its lines in today's decision log
  worked_today: number
  // The gateway config version these settings are from; an edit sends it back (see `onConfigVersion`)
  config_version_id: number | null
}

export const getAgents = () => apiGet<AgentSummary[]>('/api/v1/agents')

// ---- One agent's settings, edited on the config version the page read ----
export type AgentSettingsPatch = {
  enabled?: boolean
  heartbeat_enabled?: boolean
  heartbeat_interval_minutes?: number
  skills?: string[]
}
export type AgentSettingsResult = ApplyResult & {
  // The settings that actually changed ("enabled", "skills", ...)
  changed: string[]
}
export const patchAgentSettings = (agentId: string, patch: AgentSettingsPatch, versionId: number) =>
  apiPatch<AgentSettingsResult>(`/api/v1/agents/${agentId}`, patch, onConfigVersion(versionId))

// ---- The skills the app ships with: a grant is a choice from this list, not a typed id ----
export type SkillCatalogEntry = {
  skill_id: string
  summary: string
  effect: 'read' | 'action'
  // false: a placeholder with the real interface that returns an empty result
  working: boolean
  granted_to: string[]
}
export const getSkillCatalog = () => apiGet<SkillCatalogEntry[]>('/api/v1/agents/skills')

// ---- What an agent is doing, in sentences built from what was recorded ----
export type NarrationLine = { kind: 'state' | 'heartbeat' | 'work' | 'gap'; text: string }
export type AgentNarration = { agent_id: string; as_of: string; lines: NarrationLine[] }
export const getAgentNarration = (agentId: string) =>
  apiGet<AgentNarration>(`/api/v1/agents/${agentId}/narration`)

// ---- Per-agent activity: heartbeat self-checks and the agent's decisions in the orchestrator's log ----
export type AgentHeartbeatEntry = {
  status: string
  details: Record<string, unknown> | null
  checked_at: string
}
export type AgentDecisionEntry = {
  step: string
  verdict: string
  symbol: string | null
  reason: string
  mode: string
  at: string
}
export type AgentActivity = {
  agent_id: string
  heartbeats: AgentHeartbeatEntry[]
  decisions: AgentDecisionEntry[]
}
export const getAgentActivity = (agentId: string) =>
  apiGet<AgentActivity>(`/api/v1/agents/${agentId}/activity`)

export type SetAgentIdentityInput = {
  name?: string
  emoji?: string
  avatar?: string
  theme?: string
  voice?: string
}

export const putAgentIdentity = (agentId: string, body: SetAgentIdentityInput, versionId: number) =>
  apiPut<ApplyResult>(`/api/v1/agents/${agentId}/identity`, body, onConfigVersion(versionId))

export type PromptVersion = {
  id: string
  agent_id: string
  version_number: number
  content: string
  status: 'draft' | 'active' | 'superseded'
  diff_from_previous: string | null
  created_by: string | null
  created_at: string
  activated_at: string | null
}

export const listPromptVersions = (agentId: string) =>
  apiGet<PromptVersion[]>(`/api/v1/agents/${agentId}/prompt-versions`)
export const createPromptVersion = (agentId: string, content: string) =>
  apiPost<PromptVersion>(`/api/v1/agents/${agentId}/prompt-versions`, { content })
export const activatePromptVersion = (agentId: string, versionId: string) =>
  apiPost<PromptVersion>(`/api/v1/agents/${agentId}/prompt-versions/${versionId}/activate`)

// ---- WebSocket payload shapes (src/api/routes/websockets.py) ----
export type ActivityEvent = {
  id: string
  sequence: number
  actor: string
  action: string
  entity_type: string
  entity_id: string
  details: unknown
  created_at: string
}
export type ActivityFeedMessage =
  | { type: 'backfill'; events: ActivityEvent[] }
  | { type: 'event'; event: ActivityEvent }

/** Each agent's work on a day, from the orchestrator's decision log (one pipeline, stage C). */
export interface AgentWork {
  agent: string
  decisions: number
  steps: Record<string, number>
  last_at: string | null
  last: string
  symbol: string | null
}
export const getAgentsWork = (day?: string) => apiGet<AgentWork[]>(`/api/v1/orchestrator/agents${day ? `?day=${day}` : ''}`)
