// The portfolio and the investor reports.
import { apiGet, apiPost } from './client'

export type PortfolioSummary = {
  as_of: string
  playbooks_on: boolean
  mode: string
  // the orchestrator's closed paper trades today, after their costs
  paper_realized_pnl_today: number
  paper_costs_today: number
  paper_open_position_count: number
  // the orchestrator's closed live trades today, after costs at the broker's fills
  live_realized_pnl_today: number
  live_position_count: number
  broker_configured: boolean
  broker_name: string | null
  available_margin: number | null
  used_margin: number | null
}
export const getPortfolioSummary = () => apiGet<PortfolioSummary>('/api/v1/portfolio/summary')

export type PortfolioExposureEntry = {
  mode: 'paper' | 'live'
  playbook: string
  symbol: string
  instrument: string
  exposure: number
}
export type PortfolioRiskMetrics = {
  as_of: string
  open_position_count: number
  total_exposure: number
  exposure_by_position: PortfolioExposureEntry[]
  largest_position_concentration_pct: number | null
  broker_configured: boolean
  margin_utilization_pct: number | null
}
export const getPortfolioRiskMetrics = () =>
  apiGet<PortfolioRiskMetrics>('/api/v1/portfolio/risk-metrics')

// ---- Trades > Reports (Phase 19, docs/phase19-audit.md Part 2.5/3.3) --
// real markdown narratives from src.orchestration.investor_reporting,
// browsable here, plus a manual "generate now" trigger for ops. ----
export type InvestorReportSummary = {
  id: string
  period_start: string
  period_end: string
  cadence: string
  generated_at: string
}
export type InvestorReport = InvestorReportSummary & {
  content_markdown: string
  generated_by: string
}
export const listInvestorReports = () => apiGet<InvestorReportSummary[]>('/api/v1/investor-reports')
export const getInvestorReport = (reportId: string) =>
  apiGet<InvestorReport>(`/api/v1/investor-reports/${reportId}`)
export const generateInvestorReport = (input: {
  period_start: string
  period_end: string
  cadence?: string
}) => apiPost<InvestorReport>('/api/v1/investor-reports/generate', input)
