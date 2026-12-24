// The Screener, its journal and the watchlist.
import { apiDelete, apiGet, apiGetPage, apiPost, apiPut } from './client'

// ---- The minute Screener (analytics, not advice): read-only, every role ----
export type ScreenerState =
  | 'off'
  | 'no_broker'
  | 'token_expired'
  | 'closed'
  | 'starting'
  | 'preparing'
  | 'running'
  | 'idle'
export type ScreenerStatus = {
  state: ScreenerState
  // In words: why nothing is computed, or what is being done
  detail: string
  broker: string | null
  // "regular", or a special session's name, while one is in progress
  session: string | null
  universe: number
  last_sweep_at: string | null
  last_minute_at: string | null
  baselines_ready: boolean
  // Stocks whose quote stopped updating, left off the boards
  stale: number
  // More than 20% of the universe stale
  partial_data: boolean
  // How prices are read now: quotes every 5 s, or Zerodha's live stream
  feed: 'polling' | 'streaming'
  // Why it is polling when streaming was chosen; empty otherwise
  feed_detail: string
  last_tick_at: string | null
  disclaimer: string
}
// One session's comparison of the in-session bars with the official candles (bar_check). The shares and
// gaps are null when no minute was compared (a session recovered after a restart).
export type ScreenerBarCheck = {
  samples: Record<string, number>
  minutes: number
  high_exact_share: number | null
  low_exact_share: number | null
  high_gap_pct_mean: number | null
  low_gap_pct_mean: number | null
  high_gap_pct_max: number | null
  low_gap_pct_max: number | null
}
export type ScreenerFeedCheck = {
  day: string
  recovered: boolean
  // Downloaded official candles: never had in-session bars, so never a check
  backfilled: boolean
  stocks: number
  // null: backfilled, or kept before the check existed
  bar_check: ScreenerBarCheck | null
}
export type ScreenerFeedQuality = {
  // Newest first, the last 25 kept sessions at most
  sessions: ScreenerFeedCheck[]
  disclaimer: string
}
export type ScreenerBoardRow = {
  rank: number
  // null: not on this board a minute before
  previous_rank: number | null
  symbol: string
  // null: unclassified, never guessed
  sector: string | null
  score: number
  last_price: number
  components: Record<string, number | null>
  // Components that could not be computed, by name
  missing: string[]
  efficiency_ratio: number | null
  rvol: number | null
}
export type ScreenerBoard = {
  status: ScreenerStatus
  // false: nothing screened yet (empty boards), or a past session's board
  live: boolean
  as_of: string | null
  day: string | null
  session: { kind: string; name: string | null; closes: string } | null
  // The session's last board, rebuilt from the official candles after the close
  final: boolean
  universe: number
  stale: number
  partial_data: boolean
  baselines_ready: boolean
  bullish: ScreenerBoardRow[]
  bearish: ScreenerBoardRow[]
  // symbol -> why it is on neither board
  off_board: Record<string, string>
  disclaimer: string
}
export type ScreenerOverviewPoint = {
  symbol: string
  sector: string | null
  // The day's move in daily ATRs
  x: number | null
  // Direction times score
  y: number | null
  rvol: number | null
  change: number
}
export type ScreenerSectorRow = {
  sector: string
  members: number
  // null: fewer than 3 members with data
  median_move: number | null
  advancers_share: number | null
  mean_strength: number | null
}
export type ScreenerOverview = {
  status: ScreenerStatus
  live: boolean
  as_of: string | null
  day: string | null
  points: ScreenerOverviewPoint[]
  breadth: { advancers: number; decliners: number; unchanged: number }
  sectors: ScreenerSectorRow[]
  leading: string[]
  lagging: string[]
  disclaimer: string
}
export type ScreenerOrderBlock = {
  direction: number
  status: 'fresh' | 'tested' | 'mitigated'
  top: number
  bottom: number
  event_kind: string
  has_fvg: boolean
  // Carried from the previous session: no time today
  prior_session: boolean
  formed_at: string | null
  candle_at: string | null
  tested_at: string | null
  mitigated_at: string | null
}
export type ScreenerSymbol = {
  status: ScreenerStatus
  // "live", or the kept session's day
  source: string
  symbol: string
  as_of: string | null
  last_price: number
  vwap: number | null
  atr_1m: number | null
  score: {
    state: string
    score: number | null
    direction: number
    reason: string
    components: Record<string, number | null>
    missing: string[]
    efficiency_ratio: number | null
    rvol: number | null
  }
  // [time, open, high, low, close, volume, oi]
  bars: [string, number, number, number, number, number, number | null][]
  order_blocks: ScreenerOrderBlock[]
  structure: { kind: string; direction: number; at: string | null; level: number }[]
  liquidity: {
    kind: string
    side: string
    level: number
    bottom: number
    top: number
    status: string
    known_at: string | null
    event_at: string | null
  }[]
  support: { price: number; reasons: string[] }[]
  resistance: { price: number; reasons: string[] }[]
  disclaimer: string
}
export const getScreenerBoard = () => apiGet<ScreenerBoard>('/api/v1/screener/board')
export const getScreenerStatus = () => apiGet<ScreenerStatus>('/api/v1/screener/status')
export const getScreenerOverview = () => apiGet<ScreenerOverview>('/api/v1/screener/overview')
// How each kept session's bars, built during the session, compared with the official candles.
export const getScreenerFeedQuality = () => apiGet<ScreenerFeedQuality>('/api/v1/screener/feed-quality')
export const getScreenerSymbol = (symbol: string) =>
  apiGet<ScreenerSymbol>(`/api/v1/screener/symbol/${encodeURIComponent(symbol)}`)

// ---- Screener > Journal and the watchlist (backend src/api/routes/screener_journal.py) ----
export type JournalSide = 'long' | 'short'
/** What was traded: the cash market, futures, or options (whose prices are the premium). */
export type JournalInstrument = 'equity' | 'futures' | 'options'
/** The cost model's charges for both legs of a closed trade, each line in rupees. */
export type JournalChargeEstimate = {
  basis: 'intraday' | 'delivery' | 'futures' | 'options'
  brokerage: number
  stt: number
  exchange_txn_charges: number
  sebi_fee: number
  stamp_duty: number
  gst: number
  total: number
}
/** Where the stock stood on the Screener's board at the entry time: a copy kept with the entry. */
export type JournalBoardContext = {
  as_of: string | null
  day: string | null
  final: boolean
  where: 'bullish' | 'bearish' | 'off' | 'absent'
  rank: number | null
  score: number | null
  reason: string | null
}
export type JournalEntry = {
  id: string
  symbol: string
  side: JournalSide
  instrument: JournalInstrument
  quantity: number
  entered_at: string
  entry_price: number
  exited_at: string | null
  exit_price: number | null
  // (exit - entry) x quantity, signed for the side; gross of charges. Null while open.
  gross_pnl: number | null
  // From the contract note; replaces the estimate.
  actual_charges: number | null
  // Null while open, or when none can be made (the note says why).
  charges_estimate: JournalChargeEstimate | null
  charges_estimate_note: string | null
  // The charges the net takes off, and where they come from.
  charges: number | null
  charges_source: 'actual' | 'estimated' | null
  // gross_pnl less charges; null while open or with no charges to take off.
  net_pnl: number | null
  tags: string[]
  notes: string
  screener_context: JournalBoardContext | null
  screener_context_note: string | null
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
}
/** Times carry their offset (an IST time is sent as +05:30). */
export type JournalEntryRequest = {
  symbol: string
  side: JournalSide
  instrument: JournalInstrument
  quantity: number
  entered_at: string
  entry_price: number
  exited_at: string | null
  exit_price: number | null
  actual_charges: number | null
  tags: string[]
  notes: string
}
export type JournalQuery = {
  exited_from?: string
  exited_to?: string
  symbol?: string
  tag?: string
  limit?: number
}
export function listJournalEntries(query: JournalQuery = {}) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) if (value !== undefined && value !== '') params.set(key, String(value))
  const qs = params.toString()
  return apiGetPage<JournalEntry>(`/api/v1/screener/journal${qs ? `?${qs}` : ''}`)
}
export const addJournalEntry = (body: JournalEntryRequest) => apiPost<JournalEntry>('/api/v1/screener/journal', body)
export const replaceJournalEntry = (id: string, body: JournalEntryRequest) =>
  apiPut<JournalEntry>(`/api/v1/screener/journal/${encodeURIComponent(id)}`, body)
export const removeJournalEntry = (id: string) => apiDelete<void>(`/api/v1/screener/journal/${encodeURIComponent(id)}`)

export type ScreenerWatch = { symbol: string; added_by: string; added_at: string }
export const getScreenerWatchlist = () => apiGet<ScreenerWatch[]>('/api/v1/screener/watchlist')
export const watchScreenerSymbol = (symbol: string) => apiPost<ScreenerWatch>('/api/v1/screener/watchlist', { symbol })
export const unwatchScreenerSymbol = (symbol: string) =>
  apiDelete<void>(`/api/v1/screener/watchlist/${encodeURIComponent(symbol)}`)
