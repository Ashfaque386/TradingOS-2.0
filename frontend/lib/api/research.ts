// Playbook backtests and the off-day research.
import { apiGet, apiPost } from './client'

/** Backtests of the playbooks (backend/src/orchestrator/backtest.py). */
export interface PlaybookBacktestTrade { day: string; symbol: string; playbook: string; side: string; instrument: string; net: number; r: number | null; exit: string | null }
export interface PlaybookBacktestScore { trades: number; won: number; net: number; avg_r: number | null; by_playbook: Record<string, number> }
export interface PlaybookBacktest {
  id: string
  status: 'running' | 'done' | 'failed'
  requested_by: string
  started_at: string
  finished_at: string | null
  first_day: string | null
  last_day: string | null
  days: number
  params: { first_day?: string; last_day?: string; playbooks?: string[]; settings?: Record<string, number | string> }
  results: {
    score?: PlaybookBacktestScore
    by_playbook?: Record<string, PlaybookBacktestScore>
    trades?: PlaybookBacktestTrade[]
    curve?: { day: string; symbol: string; total: number }[]
    modelled?: boolean
  }
  error: string | null
}
export interface PlaybookBacktestRequest { first_day: string; last_day: string; playbooks: string[]; settings: Record<string, number | string> }
export const listPlaybookBacktests = () => apiGet<PlaybookBacktest[]>('/api/v1/research/backtests')
export const getPlaybookBacktest = (id: string) => apiGet<PlaybookBacktest>(`/api/v1/research/backtests/${id}`)
export const startPlaybookBacktest = (body: PlaybookBacktestRequest) => apiPost<PlaybookBacktest>('/api/v1/research/backtests', body)
// ---- The off-day research (backend/src/orchestrator/research.py, Phase 6) ----

export interface ResearchScore {
  trades: number
  won: number
  net: number
  avg_r: number | null
  /** The average before costs and what the costs were, in R; an older study has neither. */
  gross_r?: number | null
  cost_r?: number | null
  by_playbook: Record<string, number>
}
export interface WalkForwardStep {
  part: number
  train: [string, string]
  test: [string, string]
  picked: string
  picked_out_of_sample: ResearchScore
  current_out_of_sample: ResearchScore
}
export interface ResearchProposal {
  id: string
  study_id: string
  key: string
  current: number | string | null
  proposed: number | string
  reason: string
  evidence: Record<string, unknown>
  status: 'pending' | 'approved' | 'rejected' | 'superseded'
  decided_by: string | null
  decided_at: string | null
  created_at: string
}
export interface ResearchStudy {
  id: string
  status: 'running' | 'done' | 'failed'
  requested_by: string
  started_at: string
  finished_at: string | null
  first_day: string | null
  last_day: string | null
  days: number
  params: { days?: number; variants?: string[]; current?: Record<string, number> }
  results: {
    setups?: number
    variants?: string[]
    overall?: Record<string, ResearchScore>
    walk_forward?: { steps: WalkForwardStep[]; picked_out_of_sample: ResearchScore; current_out_of_sample: ResearchScore; picks: Record<string, number> }
    verdict?: string
  }
  report: string
  error: string | null
  proposals: ResearchProposal[]
}
export const getResearchStudies = () => apiGet<ResearchStudy[]>('/api/v1/research/studies')
export const getResearchStudy = (id: string) => apiGet<ResearchStudy>(`/api/v1/research/studies/${id}`)
export const startResearchStudy = (days = 30) => apiPost<ResearchStudy>('/api/v1/research/studies', { days })
export const approveResearchProposal = (id: string) => apiPost<ResearchProposal>(`/api/v1/research/proposals/${id}/approve`, {})
export const rejectResearchProposal = (id: string) => apiPost<ResearchProposal>(`/api/v1/research/proposals/${id}/reject`, {})
