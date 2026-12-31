// Playbook backtests and the off-day research.
import { apiGet, apiPost, apiPut } from './client'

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
export const startPlaybookBacktest = (body: PlaybookBacktestRequest) => apiPost<PlaybookBacktest>('/api/v1/research/backtests', body)
// ---- The evening research (backend/src/orchestrator/research.py) ----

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
  /** A limit on the money: whoever governs those decides it, and it is asked for as every limit is. */
  risk_limit: boolean
  /** Said when it is approved: someone else still has to agree before it is in force. */
  needs_second_person: boolean
}
/** A change the optimization agent asked to try. It was shown the older half of the days only. */
export interface ResearchIdea {
  name: string
  key: string
  value: number | string | null
  why: string
  /** Why it was not tried, or null when it was. */
  refused: string | null
  unseen?: ResearchScore
  current_unseen?: ResearchScore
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
  params: { days?: number; variants?: string[]; current?: Record<string, unknown>; progress?: { what: 'steps' | 'ideas'; played: number; of: number } }
  results: {
    setups?: number
    variants?: string[]
    overall?: Record<string, ResearchScore>
    walk_forward?: { steps: WalkForwardStep[]; picked_out_of_sample: ResearchScore; current_out_of_sample: ResearchScore; picks: Record<string, number> }
    verdict?: string
    ideas?: ResearchIdea[]
    /** Why there are none. */
    ideas_note?: string | null
    ideas_shown?: [string, string]
  }
  report: string
  error: string | null
  proposals: ResearchProposal[]
}
export const getResearchStudies = () => apiGet<ResearchStudy[]>('/api/v1/research/studies')
/** Over as many days as Settings > Trading desk says. */
export const startResearchStudy = () => apiPost<ResearchStudy>('/api/v1/research/studies', {})
export const approveResearchProposal = (id: string) => apiPost<ResearchProposal>(`/api/v1/research/proposals/${id}/approve`, {})
export const rejectResearchProposal = (id: string) => apiPost<ResearchProposal>(`/api/v1/research/proposals/${id}/reject`, {})

/** One new trading rule tested on years of prices (backend/src/orchestrator/rule_tests.py). */
export interface RuleScore {
  trades: number
  won: number
  net: number
  avg_r: number | null
  gross_r: number | null
  /** Standard errors above zero. */
  t: number | null
  /** What it made more than simply holding the same stocks, in rupees: rules that hold for days. */
  over_holding?: number
}
export interface RuleTest {
  id: string
  name: string
  does: string
  universe: string
  traded_on: string
  settings: Record<string, number | string | null>
  source: 'standard' | 'agent'
  why: string
  status: 'waiting' | 'done' | 'failed'
  passed: boolean | null
  results: {
    why?: string
    shown?: RuleScore
    years?: (RuleScore & { to: string })[]
    /** Null while its hidden year was not looked at. */
    hidden?: RuleScore | null
    names?: number
    first_day?: string
    last_day?: string
  }
  error: string | null
  tested_at: string | null
}
export interface RuleTests {
  history: {
    wanted: number
    started: number
    complete: number
    years: number
    days: number
    last_session: string
    through: string | null
    running: boolean
    at: string | null
    note: string | null
    failed: Record<string, string>
  }
  testing: { done: number; of: number; tests: number } | null
  note: string | null
  tests: RuleTest[]
}
export const getRuleTests = () => apiGet<RuleTests>('/api/v1/research/rules')

/** What the research may do with one setting (backend/src/orchestrator/research_ranges.py). */
export interface ResearchRange {
  key: string
  setting: string
  label: string
  unit: string | null
  /** In words; empty for a number. */
  choices: string[]
  /** The furthest a range may go. */
  minimum: number | null
  maximum: number | null
  risk_limit: boolean
  on: boolean
  low: number | null
  high: number | null
}
export const getResearchRanges = () => apiGet<ResearchRange[]>('/api/v1/research/ranges')
export const saveResearchRanges = (ranges: Record<string, Pick<ResearchRange, 'on' | 'low' | 'high'>>) => apiPut<ResearchRange[]>('/api/v1/research/ranges', { ranges })

/** Whether one lot of a name fits the limits, one way of trading it (backend/src/orchestrator/fit.py). */
export interface FitWay { fits: boolean; words: string; loss: number | null; tied_up: number | null }
export interface FitRow { symbol: string; is_index: boolean; price: number; lot: number; share: FitWay; future: FitWay; up: FitWay; down: FitWay }
export interface MoneyFits {
  /** The session whose closing prices were used; null while none are kept. */
  day: string | null
  max_loss: number
  position: number
  counts: { names: number; shares: number; futures: number; options: number }
  rows: FitRow[]
}
export const getMoneyFits = () => apiGet<MoneyFits>('/api/v1/research/fits')
