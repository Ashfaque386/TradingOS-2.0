// What stands above the agents: kill switches, equity, sign-offs, risk limits.
import { apiGet, apiPost } from './client'

// ---- Kill switch ----
export type KillSwitchMode = 'live' | 'paper'
export type KillSwitchState = {
  mode: string
  tripped: boolean
  trip_reason: string | null
  last_drawdown_pct: number | null
  threshold_pct: number
  tripped_at?: string | null
  reset_at?: string | null
  reset_reason?: string | null
}

export const getKillSwitch = (mode: KillSwitchMode) =>
  apiGet<KillSwitchState>(`/api/v1/kill-switch/${mode}`)
export const resetKillSwitch = (mode: KillSwitchMode, reason?: string) =>
  apiPost<KillSwitchState>(`/api/v1/kill-switch/${mode}/reset`, { reason })

// ---- Equity and the automatic kill switch ----
export type EquitySnapshot = {
  taken_at: string
  // null: it could not be measured (an unpriced position, no starting capital); `note` says why
  equity: number | null
  capital_base: number | null
  realized_net: number | null
  unrealized: number | null
  open_positions: number
  unpriced_positions: number
  price_source: 'real' | 'synthetic' | 'none'
  peak_equity: number | null
  drawdown_pct: number | null
  note: string | null
}
export type EquityHistory = {
  mode: KillSwitchMode
  // oldest first
  snapshots: EquitySnapshot[]
  threshold_pct: number
}
export const getEquityHistory = (mode: KillSwitchMode, limit = 500) =>
  apiGet<EquityHistory>(`/api/v1/equity/${mode}?limit=${limit}`)

export type EvaluateKillSwitchResult = {
  outcome: 'ok' | 'tripped' | 'already_tripped' | 'cannot_evaluate'
  snapshot: EquitySnapshot
  kill_switch: KillSwitchState
}
// Measure the equity now and run the check the scheduler runs.
export const evaluateKillSwitch = (mode: KillSwitchMode) =>
  apiPost<EvaluateKillSwitchResult>(`/api/v1/kill-switch/${mode}/evaluate`)
// A drill: judge numbers an operator supplies. The threshold is for this check only and is not stored.
export const checkKillSwitchDrill = (
  mode: KillSwitchMode,
  body: { current_equity: number; peak_equity: number; threshold_pct?: number },
) => apiPost<KillSwitchState>(`/api/v1/kill-switch/${mode}/check`, body)

// ---- Approvals (the go-live sign-off; older strategy sign-offs stay in the history) ----
export type ApprovalRequestDto = {
  id: string
  subject_type: string
  subject_id: string
  transition_type: string
  status: string
  requested_by: string | null
  reason: string | null
  decided_by: string | null
  decided_at: string | null
  // What the decider wrote when they approved or rejected; `reason` is why it was asked for.
  decision_reason?: string | null
  created_at: string
  // What the ids stand for, where known: the strategy's name, the people by e-mail.
  subject_label?: string | null
  requested_by_label?: string | null
  decided_by_label?: string | null
}

export const listApprovals = (statusFilter?: string) =>
  apiGet<ApprovalRequestDto[]>(`/api/v1/approvals${statusFilter ? `?status_filter=${statusFilter}` : ''}`)

export const decideApproval = (approvalId: string, approve: boolean, reason?: string) =>
  apiPost<ApprovalRequestDto>(`/api/v1/approvals/${approvalId}/decide`, { approve, reason })

export type SignoffSnapshot = {
  type: 'snapshot'
  server_time: string
  approvals: ApprovalRequestDto[]
  intents: never[]
}

export type RiskLimitChange = {
  id: string
  limit_name: string
  proposed_value: number
  reason: string | null
  status: string
  staged_by: string
  staged_at: string
  confirmed_by: string | null
  confirmed_at: string | null
  applied_by: string | null
  applied_at: string | null
  rejected_by: string | null
  rejected_at: string | null
  rejection_reason: string | null
  // The same people by e-mail, where the id is a known user.
  staged_by_label: string | null
  confirmed_by_label: string | null
  applied_by_label: string | null
  rejected_by_label: string | null
}
// The limits that can be staged, with what is in force.
export type RiskLimitCatalogEntry = {
  name: string
  label: string
  description: string
  unit: string
  default: number
  minimum: number
  maximum: number
  // false: nothing reads this limit yet, so changing it changes nothing
  enforced: boolean
  effective: number
  applied: boolean
}
export const listRiskLimitCatalog = () => apiGet<RiskLimitCatalogEntry[]>('/api/v1/risk-limits/catalog')
export const rejectRiskLimitChange = (changeId: string, reason?: string) =>
  apiPost<RiskLimitChange>(`/api/v1/risk-limits/${changeId}/reject`, { reason })
export type RiskLimit = { name: string; value: number }
export const listRiskLimits = () => apiGet<RiskLimit[]>('/api/v1/risk-limits')
export const listRiskLimitChanges = (statusFilter?: string) =>
  apiGet<RiskLimitChange[]>(`/api/v1/risk-limits/changes${statusFilter ? `?status_filter=${statusFilter}` : ''}`)
export const stageRiskLimitChange = (limitName: string, proposedValue: number, reason?: string) =>
  apiPost<RiskLimitChange>('/api/v1/risk-limits/stage', { limit_name: limitName, proposed_value: proposedValue, reason })
export const confirmRiskLimitChange = (changeId: string) =>
  apiPost<RiskLimitChange>(`/api/v1/risk-limits/${changeId}/confirm`)
export const applyRiskLimitChange = (changeId: string) =>
  apiPost<RiskLimitChange>(`/api/v1/risk-limits/${changeId}/apply`)
