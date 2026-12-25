// Market data: the session, prices, holidays, instruments, results, the economic calendar.
import { DEFAULT_PARAMS, type IndicatorParams, indicatorQuery } from '@/lib/indicator-params'
import { apiDelete, apiGet, apiGetPage, apiPost, apiPut } from './client'

// ---- Market hours ----
export type MarketHours = { is_open: boolean; as_of: string }
export const getMarketHours = () => apiGet<MarketHours>('/api/v1/market-data/market-hours')

// ---- Market data: pulse, freshness, instruments ----
export type MarketPulse = {
  as_of: string
  india_vix: number
  sector_indices_change_pct: Record<string, number>
  global_indices_change_pct: Record<string, number>
}
export const getMarketPulse = () => apiGet<MarketPulse>('/api/v1/market-data/pulse')

export type FreshnessRecord = {
  symbol: string
  data_type: string
  data_date: string
  row_count: number
  ingested_at: string
}
export const getFreshness = (symbol: string) => apiGet<FreshnessRecord[]>(`/api/v1/market-data/freshness/${symbol}`)

export type IndicatorSeries = {
  symbol: string
  dates: string[]
  close: number[]
  sma: (number | null)[]
  sma_window: number
  ema: (number | null)[]
  ema_span: number
  rsi: (number | null)[]
  rsi_period: number
  macd: (number | null)[]
  macd_signal: (number | null)[]
  macd_histogram: (number | null)[]
  bollinger_upper: (number | null)[]
  bollinger_middle: (number | null)[]
  bollinger_lower: (number | null)[]
  // What the series was computed with (the SMA, EMA and RSI carry theirs above)
  macd_fast: number
  macd_slow: number
  macd_signal_period: number
  bollinger_window: number
  bollinger_std: number
  lookback_days: number
}
export const getIndicators = (symbol: string, params: IndicatorParams = DEFAULT_PARAMS) =>
  apiGet<IndicatorSeries>(`/api/v1/market-data/indicators/${encodeURIComponent(symbol)}?${indicatorQuery(params)}`)

// ---- The trading holidays the calendar knows for a year ----
export type HolidayEntry = {
  date: string
  weekday: string
  name: string | null
  source: string // in words
  /** built_in: a fixed date, which cannot be changed; settings: a person's, which the daily check leaves alone. */
  origin: 'built_in' | 'file' | 'nse' | 'settings'
  /** Whether NSE's own list has it; null when that year's list was never read. */
  on_nse_list: boolean | null
  // A holiday that falls on a Saturday or Sunday changes nothing: the exchange is shut anyway
  on_weekend: boolean
}
// A session NSE announces outside 09:15-15:30 (Muhurat trading, a Saturday DR session), entered in
// Settings from its circular. Only the Screener's session clock honours it: the trading layer's
// market hours, which the order path reads, do not change.
export type SpecialSessionEntry = {
  date: string
  weekday: string
  opens: string // HH:MM, IST
  closes: string // HH:MM, IST
  name: string
  // The day is otherwise a holiday or a weekend
  on_closed_day: boolean
}
/** A listed date somebody removed: it stays removed until it is put back. */
export type LeftOutHoliday = { date: string; weekday: string; name: string; removed_by: string; on_nse_list: boolean | null }
export type CalendarChange = { day: string; name: string; what: 'added' | 'renamed' | 'dropped' }
/** How the daily check of NSE's own list is doing. */
export type NseCalendarState = {
  enabled: boolean
  checked_at: string | null
  read_at: string | null
  /** What the newest check could not do, in words. */
  problem: string | null
  list_url: string | null
  /** The day NSE says has Muhurat trading; it publishes the hours later. */
  muhurat: string | null
  changed_at: string | null
  changes: CalendarChange[]
}
/** What "Check now" did. */
export type CalendarCheck = { ok: boolean; summary: string; changes: CalendarChange[] }
export type Holidays = {
  year: number
  holidays: HolidayEntry[]
  special_sessions: SpecialSessionEntry[]
  left_out: LeftOutHoliday[]
  nse: NseCalendarState
  // False: neither the calendar file nor Settings lists anything for this year, so its movable holidays are being treated as trading days
  calendar_file_covers_year: boolean
  warning: string | null
}
export const getHolidays = (year?: number) =>
  apiGet<Holidays>(`/api/v1/market-data/holidays${year === undefined ? '' : `?year=${year}`}`)

// ---- Settings > NSE calendar: a person's changes, and reading NSE's list now ----
export type NseHolidayChange = { date: string; name: string }
export const addNseHoliday = (date: string, name: string) =>
  apiPost<NseHolidayChange>('/api/v1/settings/nse-holidays', { date, name })
export const changeNseHoliday = (day: string, date: string, name: string) =>
  apiPut<NseHolidayChange>(`/api/v1/settings/nse-holidays/${encodeURIComponent(day)}`, { date, name })
export const checkNseHolidays = () => apiPost<CalendarCheck>('/api/v1/settings/nse-holidays/check')
export const removeNseHoliday = (date: string) =>
  apiDelete<NseHolidayChange>(`/api/v1/settings/nse-holidays/${encodeURIComponent(date)}`)
export type NseSpecialSessionChange = { date: string; opens: string; closes: string; name: string }
export const addNseSpecialSession = (date: string, opens: string, closes: string, name: string) =>
  apiPost<NseSpecialSessionChange>('/api/v1/settings/nse-special-sessions', { date, opens, closes, name })
export const removeNseSpecialSession = (date: string, opens: string) =>
  apiDelete<NseSpecialSessionChange>(
    `/api/v1/settings/nse-special-sessions/${encodeURIComponent(date)}/${encodeURIComponent(opens)}`,
  )

// ---- Data lake provenance + status (Phase 23,
// docs/phase20-old-vs-new-comparison.md item 35) -- `/provenance` is the
// raw per-run log; `/datalake/status` composes it (latest run + latest
// SUCCESSFUL run per real pipeline, never silently omitting one that has
// never run) with lake-wide symbol coverage into the single "is the lake
// healthy right now" view neither `/provenance` nor per-symbol
// `/freshness/{symbol}` answers alone. ----
export type MarketDataProvenanceEntry = {
  id: string
  pipeline: string
  source: string
  status: string
  symbols_processed: number
  rows_ingested: number
  error_message: string | null
  details: Record<string, unknown> | null
  started_at: string
  completed_at: string
}
export const listProvenance = () =>
  apiGet<MarketDataProvenanceEntry[]>('/api/v1/market-data/provenance')

export type PipelineStatusEntry = {
  pipeline: string
  last_run_status: string | null
  last_run_at: string | null
  last_run_source: string | null
  last_error: string | null
  last_success_at: string | null
}
export type DatalakeStatus = {
  as_of: string
  pipelines: PipelineStatusEntry[]
  symbols_with_daily_data: number
  symbols_with_intraday_data: number
  most_recent_daily_data_date: string | null
  most_recent_intraday_data_date: string | null
  // The day a backtest requires daily data for, and how many trading days the newest daily data is short of it
  // (0 is current; null when the lake holds no daily data)
  required_daily_data_date: string
  daily_data_behind_trading_days: number | null
}
export const getDatalakeStatus = () =>
  apiGet<DatalakeStatus>('/api/v1/market-data/datalake/status')

export type Instrument = {
  symbol: string
  exchange: string
  instrument_type: string
  isin: string | null
  lot_size: number
  tick_size: number
  underlying_symbol: string | null
  expiry_date: string | null
  strike_price: number | null
  option_type: string | null
  is_active: boolean
  last_synced_at: string
}
export type InstrumentQuery = {
  /** Any part of the symbol, in any case */
  q?: string
  instrumentType?: string
  underlying?: string
  limit?: number
  offset?: number
}
/** One page of the instrument master by symbol, and how many match in all. */
export const listInstruments = (query: InstrumentQuery = {}) => {
  const params = new URLSearchParams()
  if (query.q) params.set('q', query.q)
  if (query.instrumentType) params.set('instrument_type', query.instrumentType)
  if (query.underlying) params.set('underlying', query.underlying)
  if (query.limit !== undefined) params.set('limit', String(query.limit))
  if (query.offset) params.set('offset', String(query.offset))
  const suffix = params.toString()
  return apiGetPage<Instrument>(`/api/v1/market-data/instruments${suffix ? `?${suffix}` : ''}`)
}
/** The underlyings that have options in the master, by name. */
export const getOptionUnderlyings = () => apiGet<string[]>('/api/v1/market-data/option-underlyings')

// ---- Live option chain (Phase 16 audit follow-up D) ----
export type LiveOptionChainEntry = {
  strike: number
  call_symbol: string | null
  put_symbol: string | null
  call_ltp: number | null
  put_ltp: number | null
  call_oi: number | null
  put_oi: number | null
  call_iv: number | null
  put_iv: number | null
  call_iv_computed: number | null
  put_iv_computed: number | null
}
export type LiveOptionChain = {
  broker: string
  underlying: string
  expiry: string
  underlying_ltp: number | null
  atm_strike: number | null
  entries: LiveOptionChainEntry[]
}
export const getLiveOptionChain = (underlying: string, expiry: string) =>
  apiGet<LiveOptionChain>(
    `/api/v1/market-data/option-chain/${encodeURIComponent(underlying)}?expiry=${encodeURIComponent(expiry)}`
  )
export const getLiveOptionExpiries = (underlying: string) =>
  apiGet<string[]>(`/api/v1/market-data/option-expiries/${encodeURIComponent(underlying)}`)

// ---- Gap G28: company results, valuation and the macro calendar ----
export type FetchStatus = { pipeline: string; status: 'success' | 'partial' | 'failed' | null; completed_at: string | null; failed: string[]; error: string | null }
export type CompanyQuarter = {
  period_start: string
  period_end: string
  consolidated: boolean
  /** Rupees, as filed: revenue from operations, or a bank's total income (`revenue_basis`). */
  revenue: string | null
  revenue_basis: 'revenue_from_operations' | 'total_income'
  net_profit: string | null
  eps_basic: string | null
  audited: boolean | null
  filed_at: string | null
  filing_url: string
}
export type CompanyValuation = {
  close: string | null
  close_date: string | null
  trailing_eps: string | null
  eps_quarters: string[]
  pe: string | null
  earnings_yield_pct: string | null
  /** Why a figure is missing; null when all are there. */
  gap: string | null
  /** How the trailing EPS was worked out when not a plain sum: a split or bonus restated. */
  note: string | null
}
export type CompanyFundamentals = { symbol: string; quarters: CompanyQuarter[]; valuation: CompanyValuation }
export type FundamentalsCoverage = { symbols: { symbol: string; quarters: number; newest_quarter: string | null }[]; fetch: FetchStatus }
export type MacroEventKind = 'rbi_policy' | 'cpi' | 'iip' | 'gdp' | 'other'
export type MacroEvent = { id: string; day: string; kind: MacroEventKind; title: string; source: 'rbi' | 'mospi' | 'settings'; source_url: string | null; added_by: string | null; upcoming: boolean }
export type MacroIndicator = { indicator: 'cpi_inflation' | 'iip_growth'; month: string; value_pct: string; base_year: string; stale: boolean }
export type LeftOutMacroEvent = { day: string; kind: MacroEventKind; title: string; source: 'rbi' | 'mospi'; removed_by: string }
export type MacroCalendar = {
  events: MacroEvent[]
  indicators: MacroIndicator[]
  /** How the last read of the released figures went, and of the coming dates. */
  fetch: FetchStatus
  dates: FetchStatus
  enabled: boolean
  left_out: LeftOutMacroEvent[]
}
export const getFundamentalsCoverage = () => apiGet<FundamentalsCoverage>('/api/v1/market-data/fundamentals')
export const getCompanyFundamentals = (symbol: string) =>
  apiGet<CompanyFundamentals>(`/api/v1/market-data/fundamentals/${encodeURIComponent(symbol)}`)
export const getMacroCalendar = () => apiGet<MacroCalendar>('/api/v1/market-data/macro')
export const addMacroEvent = (day: string, kind: MacroEventKind, title: string) =>
  apiPost<MacroEvent>('/api/v1/settings/macro-events', { day, kind, title })
export const changeMacroEvent = (id: string, day: string, kind: MacroEventKind, title: string) =>
  apiPut<MacroEvent>(`/api/v1/settings/macro-events/${encodeURIComponent(id)}`, { day, kind, title })
export const checkMacroDates = () => apiPost<CalendarCheck>('/api/v1/settings/macro-events/check')
export const removeMacroEvent = (id: string) => apiDelete<MacroEvent>(`/api/v1/settings/macro-events/${encodeURIComponent(id)}`)
