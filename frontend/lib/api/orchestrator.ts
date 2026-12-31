// The trading day: status, decisions, trades, live orders, reports.
import { apiGet, apiPost, apiPut } from './client'

// ---- The Trading Day Orchestrator (backend/src/orchestrator): where the day stands, its decision
// log, turning it on or off, and replaying a recorded session. ----

export type DayState = 'pre_open' | 'open' | 'wind_down' | 'post' | 'off'

export interface OrchestratorStatus {
  enabled: boolean
  mode: string
  now: string
  day: string
  state: DayState
  label: string
  since: string | null
  until: string | null
  next_state: DayState | null
  session: { opens: string; closes: string; kind: 'regular' | 'special'; name: string | null } | null
  source: string
  watching: string[]
  triggered: Record<string, { side: 'buy' | 'sell'; time: string; price: number; pct_over: number }>
  /** whether the playbooks trade (Settings > Trading desk) */
  playbooks: boolean
  trading: TradingBook | null
}

export interface TradingBook {
  trades: number
  wins: number
  net: number
  open: { symbol: string; playbook: string; side: 'buy' | 'sell'; quantity: number; entry: number; stop: number; target: number }[]
}

export type Playbook = 'orb' | 'ob_retest' | 'sweep_reversal'

/** One paper trade a playbook took (backend/src/orchestrator/trading.py). */
export interface OrchestratorTrade {
  id: string
  day: string
  mode: 'paper' | 'live' | 'replay'
  run_id: string | null
  playbook: Playbook
  symbol: string
  side: 'buy' | 'sell'
  quantity: number
  entry_at: string
  entry_price: number
  stop: number
  target: number
  flat_by: string
  status: 'open' | 'closed'
  exit_at: string | null
  exit_price: number | null
  exit_reason: 'stop' | 'target' | 'flat_by' | 'session_end' | null
  gross_pnl: number | null
  costs: number
  net_pnl: number | null
  mark_price: number | null
  odds: { p_target?: number; p_stop?: number; p_neither?: number; edge_points?: number; seed?: number; replays?: number; pool_sessions?: number; verdict?: string; avg_R_after_costs?: number }
  details: Record<string, unknown>
  /** Phase 4: what was traded. entry/stop/target/exit prices above are the underlying's. */
  instrument: 'equity' | 'future' | 'option'
  contract: string | null
  lot_size: number
  legs: { option_type: 'CE' | 'PE'; strike: number; action: 'buy' | 'sell'; entry_price: number | null }[]
  entry_value: number | null
  exit_value: number | null
  mark_value: number | null
  price_source: string | null
  modelled: boolean
}

/** A replay's what-if values: unset, the operating values apply. */
export interface ReplayWhatIf {
  instrument?: 'cash' | 'futures' | 'options'
  capital?: number
  max_loss_per_trade?: number
  max_position_pct?: number
}

export interface OrchestratorDecision {
  id: string
  at: string
  day: string
  mode: 'paper' | 'live' | 'replay'
  run_id: string | null
  state: DayState
  step: string
  verdict: string
  agent: string | null
  symbol: string | null
  playbook: string | null
  reason: string
  details: Record<string, unknown>
}

export interface OrchestratorReplay {
  run_id: string
  day: string
  source: string
  decisions: number
  watching: string[]
  triggered: OrchestratorStatus['triggered']
  trading: TradingBook | null
}

export const getOrchestratorStatus = () => apiGet<OrchestratorStatus>('/api/v1/orchestrator/status')
export const getOrchestratorDecisions = (opts: { day?: string; runId?: string; limit?: number } = {}) => {
  const q = new URLSearchParams()
  if (opts.day) q.set('day', opts.day)
  if (opts.runId) q.set('run_id', opts.runId)
  q.set('limit', String(opts.limit ?? 200))
  return apiGet<OrchestratorDecision[]>(`/api/v1/orchestrator/decisions?${q.toString()}`)
}
export const getOrchestratorTrades = (opts: { day?: string; runId?: string } = {}) => {
  const q = new URLSearchParams()
  if (opts.day) q.set('day', opts.day)
  if (opts.runId) q.set('run_id', opts.runId)
  return apiGet<OrchestratorTrade[]>(`/api/v1/orchestrator/trades?${q.toString()}`)
}
export const setOrchestrator = (on: boolean) =>
  apiPut<OrchestratorStatus>('/api/v1/orchestrator/control', { orchestrator: on ? 'on' : 'off' })
export const getRecordedDays = () => apiGet<{ day: string; source: string }[]>('/api/v1/orchestrator/replays/days')
/** What a period's refused setups would have made (backend/src/orchestrator/refused.py). */
export interface RefusedSetups {
  setups: number
  followed: number
  won: number
  net: number
  avg_r: number | null
  not_followed: Record<string, number>
  /** one by one, the best first: a day's report only */
  rows?: { symbol: string; playbook: string; side: 'buy' | 'sell'; at: string; why: string; net: number; r: number; exit: string }[]
}
/** A daily or weekly report of the playbooks' paper trades (backend/src/orchestrator/reports.py). */
export interface OrchestratorReport {
  id: string
  kind: 'daily' | 'weekly'
  mode: string
  period_start: string
  period_end: string
  title: string
  body: string
  numbers: {
    trades: number
    open: number
    won: number
    net: number
    gross: number
    costs: number
    avg_r: number | null
    weighed: number
    skipped: Record<string, number>
    /** missing on reports written before 1 January 2027, and when nothing was refused */
    refused?: RefusedSetups
  }
  created_at: string
}
// ---- Live mode's orders (backend/src/orchestrator/live.py, Phase 7) ----

export type LiveOrderStatus = 'waiting' | 'approved' | 'submitted' | 'filled' | 'rejected' | 'cancelled' | 'failed' | 'expired' | 'declined' | 'dry_run' | 'unknown'
export interface LiveOrder {
  id: string
  day: string
  /** a stop rests at the broker from the moment its entry filled */
  kind: 'entry' | 'exit' | 'stop'
  trade_id: string | null
  symbol: string
  side: 'buy' | 'sell'
  quantity: number
  product: string
  /** the exact words that approve it, such as "BUY 44 SBIN K7Q2" */
  phrase: string
  status: LiveOrderStatus
  autonomous: boolean
  words: string
  plan: Record<string, unknown>
  created_at: string
  expires_at: string | null
  decided_by: string | null
  decided_at: string | null
  broker_name: string | null
  broker_order_id: string | null
  quote_price: number | null
  fill_price: number | null
  /** how many of `quantity` filled, once it has ended */
  filled_quantity: number | null
  reason: string | null
}
export const getLiveOrders = (day?: string) => apiGet<LiveOrder[]>(`/api/v1/orchestrator/live-orders${day ? `?day=${day}` : ''}`)
export const approveLiveOrder = (id: string, words: string) => apiPost<LiveOrder>(`/api/v1/orchestrator/live-orders/${id}/approve`, { words })
export const declineLiveOrder = (id: string) => apiPost<LiveOrder>(`/api/v1/orchestrator/live-orders/${id}/decline`, {})

export type TradeMode = 'paper' | 'live'
export const getOrchestratorReports = (kind?: 'daily' | 'weekly', limit = 30, mode?: TradeMode) => {
  const q = new URLSearchParams({ limit: String(limit) })
  if (kind) q.set('kind', kind)
  if (mode) q.set('mode', mode)
  return apiGet<OrchestratorReport[]>(`/api/v1/orchestrator/reports?${q.toString()}`)
}
export const getJournal = (since: string, until?: string, mode?: TradeMode) => {
  const q = new URLSearchParams({ since, limit: '2000' })
  if (until) q.set('until', until)
  if (mode) q.set('mode', mode)
  return apiGet<OrchestratorTrade[]>(`/api/v1/orchestrator/trades?${q.toString()}`)
}
/** Today's money in one mode, from the orchestrator's own trades (the session's mode by default). */
export interface OrchestratorPnl {
  mode: TradeMode
  day: string
  closed: number
  open: number
  realized_gross: number
  realized_costs: number
  realized_net: number
  /** the open trades at their last mark, less what it cost to open them */
  open_net: number
  marked_at: string | null
}
/** The go-live gate for the orchestrator (backend/src/orchestrator/go_live.py, one pipeline stage B). */
export interface GoLiveState {
  eligible: boolean
  checks: Record<string, boolean>
  reasons: string[]
  trades: number
  calendar_days: number
  clean_dry_run_days: number
  win_rate: number | null
  research_win_rate: number | null
  excluded_modelled: number
  first_trade_day: string | null
  dry_run_days: number
  dry_run_failed_days: number
  notes: string[]
  sign_off: { id: string; status: 'pending' | 'approved' | 'rejected'; requested_at: string | null; decided_at: string | null; problem: string | null } | null
  live_allowed: boolean
  /** Whether the live starting capital is set; live is refused without it. */
  capital_set: boolean
  /** Whether the sign-off needs someone other than the person who asked (Settings > Security). */
  second_person: boolean
}
export const getGoLive = () => apiGet<GoLiveState>('/api/v1/orchestrator/go-live')
export const requestGoLiveSignOff = () => apiPost<{ id: string; status: string; reason: string }>('/api/v1/orchestrator/go-live/sign-off', {})
export const getOrchestratorPnl = (mode?: TradeMode) =>
  apiGet<OrchestratorPnl>(`/api/v1/orchestrator/pnl${mode ? `?mode=${mode}` : ''}`)

export const replayRecordedDay = (day: string, watchCount = 10, whatIf: ReplayWhatIf = {}) =>
  apiPost<OrchestratorReplay>('/api/v1/orchestrator/replays', { day, watch_count: watchCount, ...whatIf })

export interface Lane {
  symbol: string
  opening_range: [number, number] | null
  /** [start "HH:MM", open, high, low, close], 5-minute bars, oldest first */
  bars: [string, number, number, number, number][]
}
export const getLanes = (symbols: string[], day?: string) => {
  const q = new URLSearchParams({ symbols: symbols.join(',') })
  if (day) q.set('day', day)
  return apiGet<{ day: string; source: string; lanes: Lane[] }>(`/api/v1/orchestrator/lanes?${q.toString()}`)
}
