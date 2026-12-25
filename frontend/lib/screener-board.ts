// What Markets > Boards decides, with no browser and no backend: which notice the Screener's
// state calls for, how a rank moved, how the five score components are drawn, and how numbers and
// times are written. The pages only lay these out. docs/screener/screener-method.md is the method itself.

import type { ScreenerBoard, ScreenerBoardRow, ScreenerState, ScreenerStatus } from './api'
import { clock12 } from './today'

export const IST_ZONE = 'Asia/Kolkata'

/** The state in two or three words, for the status line. */
export const STATE_LABEL: Record<ScreenerState, string> = {
  off: 'Switched off',
  no_broker: 'No broker connected',
  token_expired: 'Broker session expired',
  closed: 'Market closed',
  starting: 'Starting',
  preparing: 'Preparing',
  running: 'Live',
  idle: 'Idle',
}

/** How prices are being read, in a few words, for the status line. */
export function feedLabel(status: Pick<ScreenerStatus, 'feed'>): string {
  return status.feed === 'streaming' ? 'live stream (Zerodha)' : 'quotes every 5 s'
}

export type NoticeTone = 'info' | 'warning' | 'error'
export type ScreenerNotice = { id: string; tone: NoticeTone; title: string; body: string }

type BoardFacts = Pick<
  ScreenerBoard,
  'status' | 'live' | 'as_of' | 'day' | 'final' | 'universe' | 'stale' | 'partial_data' | 'baselines_ready' | 'bullish' | 'bearish' | 'off_board'
>

const WARMING_UP = 'warming up'

/** Every notice the board calls for, most important first. None while a live board is complete. */
export function boardNotices(board: BoardFacts): ScreenerNotice[] {
  const notices: ScreenerNotice[] = []
  const { status } = board
  const rows = board.bullish.length + board.bearish.length
  const screened = board.as_of !== null

  if (status.state !== 'running') {
    notices.push({ id: `state-${status.state}`, tone: stateTone(status.state), title: STATE_LABEL[status.state], body: stateBody(status) })
  }

  if (screened && !board.live) {
    notices.push(
      board.final
        ? {
            id: 'final',
            tone: 'info',
            title: `Final board of ${formatDay(board.day)}`,
            body: "Not live: rebuilt after the close from the broker's official 1-minute candles. It stays until the next session's first board.",
          }
        : {
            id: 'not-live',
            tone: 'warning',
            title: `Last board, ${formatDay(board.day)} at ${formatIstTime(board.as_of)}`,
            body: 'Not live: this is the last board written before the Screener stopped. Nothing newer has been computed.',
          },
    )
  }

  if (status.state === 'running' && status.feed_detail) {
    notices.push({ id: 'feed', tone: 'info', title: 'Reading quotes every 5 seconds', body: status.feed_detail })
  }

  if (!screened && status.state === 'running') {
    notices.push({
      id: 'first-minute',
      tone: 'info',
      title: 'Waiting for the first board',
      body: 'The first board is written at the first minute close of the session. Scores start at 9:30 AM, after 15 bars.',
    })
  }

  if (screened && board.live && rows === 0) {
    const reasons = Object.values(board.off_board)
    const warming = reasons.length > 0 && reasons.every((reason) => reason.startsWith(WARMING_UP))
    notices.push(
      warming
        ? { id: 'warming-up', tone: 'info', title: 'Warming up', body: 'Scores start at 9:30 AM, after 15 one-minute bars. Until then no stock is ranked.' }
        : { id: 'no-rows', tone: 'info', title: 'No stock is ranked this minute', body: 'Every stock is off both boards; search below to see why for each one.' },
    )
  }

  if (screened && board.live && !board.baselines_ready) {
    notices.push({
      id: 'baselines',
      tone: 'info',
      title: 'Daily history still loading',
      body: 'Until each stock’s daily candles load, the components that need them (momentum, volatility, volume, OI) are left out and named on each row.',
    })
  }

  if (board.partial_data) {
    notices.push({
      id: 'partial',
      tone: 'warning',
      title: 'Partial data',
      body: `${board.stale} of ${board.universe} stocks have a quote that stopped updating. They are left off the boards, so the ranking covers only the rest.`,
    })
  } else if (board.stale > 0) {
    notices.push({
      id: 'stale',
      tone: 'info',
      title: `${board.stale} ${board.stale === 1 ? 'stock has' : 'stocks have'} a stale quote`,
      body: 'A stock whose quote stopped updating is left off the boards until it updates again.',
    })
  }
  return notices
}

export function stateTone(state: ScreenerState): NoticeTone {
  if (state === 'no_broker' || state === 'token_expired') return 'error'
  if (state === 'idle') return 'warning'
  return 'info'
}

function stateBody(status: ScreenerStatus): string {
  if (status.detail) return status.detail
  return status.state === 'token_expired'
    ? 'Broker sessions end every day at about 6 AM. Reconnect the broker in Settings.'
    : 'The Screener is not computing right now.'
}

// ---- a row ----

export type RankChange =
  | { kind: 'new'; short: string; label: string }
  | { kind: 'up' | 'down'; by: number; short: string; label: string }
  | { kind: 'same'; short: string; label: string }

/** How a stock's rank moved since the board a minute before. A smaller rank is higher. */
export function rankChange(row: Pick<ScreenerBoardRow, 'rank' | 'previous_rank'>): RankChange {
  const { rank, previous_rank: previous } = row
  if (previous === null) return { kind: 'new', short: 'New', label: 'New on this board' }
  if (previous === rank) return { kind: 'same', short: '–', label: 'Same rank as a minute ago' }
  const by = Math.abs(previous - rank)
  return previous > rank
    ? { kind: 'up', by, short: `▲ ${by}`, label: `Up ${by} from rank ${previous}` }
    : { kind: 'down', by, short: `▼ ${by}`, label: `Down ${by} from rank ${previous}` }
}

/** The five components, in the order and with the weights of docs/screener/screener-method.md section 4. */
export const COMPONENTS = [
  { key: 'oi', label: 'OI', weight: 0.25 },
  { key: 'momentum', label: 'Momentum', weight: 0.25 },
  { key: 'price_action', label: 'Price action', weight: 0.2 },
  { key: 'volume', label: 'Volume', weight: 0.15 },
  { key: 'volatility', label: 'Volatility', weight: 0.15 },
] as const

export type ComponentBar = {
  key: string
  label: string
  weight: number
  /** 0 to 1; null when it could not be computed (it is then left out of the score). */
  value: number | null
  percent: number | null
  /** For a screen reader and a tooltip: "Momentum 72 of 100" or "OI not computed". */
  text: string
}

export function componentBars(components: Record<string, number | null>, missing: string[]): ComponentBar[] {
  const missingSet = new Set(missing.map((name) => name.toLowerCase()))
  return COMPONENTS.map(({ key, label, weight }) => {
    const raw = components[key]
    const known = typeof raw === 'number' && Number.isFinite(raw) && !missingSet.has(label.toLowerCase())
    const value = known ? Math.min(1, Math.max(0, raw)) : null
    const percent = value === null ? null : Math.round(value * 100)
    return { key, label, weight, value, percent, text: percent === null ? `${label} not computed` : `${label} ${percent} of 100` }
  })
}

// ---- finding a stock ----

export type StockWhere =
  | { symbol: string; where: 'bullish' | 'bearish'; rank: number; score: number; sector: string | null }
  | { symbol: string; where: 'off'; reason: string }

/** Stocks whose symbol contains `query`, those starting with it first, then A to Z. */
export function findStocks(board: Pick<ScreenerBoard, 'bullish' | 'bearish' | 'off_board'>, query: string, limit = 20): StockWhere[] {
  const q = query.trim().toUpperCase()
  if (!q) return []
  const all: StockWhere[] = [
    ...board.bullish.map((r) => ({ symbol: r.symbol, where: 'bullish' as const, rank: r.rank, score: r.score, sector: r.sector })),
    ...board.bearish.map((r) => ({ symbol: r.symbol, where: 'bearish' as const, rank: r.rank, score: r.score, sector: r.sector })),
    ...Object.entries(board.off_board).map(([symbol, reason]) => ({ symbol, where: 'off' as const, reason })),
  ]
  return all
    .filter((s) => s.symbol.includes(q))
    .sort((a, b) => Number(!a.symbol.startsWith(q)) - Number(!b.symbol.startsWith(q)) || a.symbol.localeCompare(b.symbol))
    .slice(0, limit)
}

/** Why stocks are off the boards, grouped ("insufficient data: …" counts as one reason), most first. */
export function offBoardReasons(offBoard: Record<string, string>): { reason: string; count: number }[] {
  const counts = new Map<string, number>()
  for (const reason of Object.values(offBoard)) {
    const key = reason.startsWith('insufficient data') ? 'insufficient data' : reason
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return [...counts].map(([reason, count]) => ({ reason, count })).sort((a, b) => b.count - a.count || a.reason.localeCompare(b.reason))
}

/** Every stock the board knows, in its order: bullish by rank, bearish by rank, then the rest A to Z. */
export function boardOrder(board: Pick<ScreenerBoard, 'bullish' | 'bearish' | 'off_board'>): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  const add = (symbol: string) => {
    if (!seen.has(symbol)) {
      seen.add(symbol)
      out.push(symbol)
    }
  }
  ;[...board.bullish].sort((a, b) => a.rank - b.rank).forEach((r) => add(r.symbol))
  ;[...board.bearish].sort((a, b) => a.rank - b.rank).forEach((r) => add(r.symbol))
  Object.keys(board.off_board).sort().forEach(add)
  return out
}

/** The stocks before and after `symbol` in `order`; null at either end or when it is not there. */
export function neighbours(order: string[], symbol: string): { previous: string | null; next: string | null } {
  const at = order.indexOf(symbol)
  if (at < 0) return { previous: null, next: null }
  return { previous: at > 0 ? order[at - 1] : null, next: at < order.length - 1 ? order[at + 1] : null }
}

// ---- formatting ----

const PRICE = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export function formatPrice(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? PRICE.format(value) : '—'
}

export function formatScore(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(Math.round(value)) : '—'
}

export function formatRatio(value: number | null | undefined, digits = 2): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—'
}

const IST_TIME = new Intl.DateTimeFormat('en-GB', { timeZone: IST_ZONE, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })

/** "10:42 AM", India time, from an ISO time in any zone; a dash when there is none. */
export function formatIstTime(iso: string | null | undefined): string {
  const minute = iso ? istMinuteOfDay(iso) : null
  return minute === null ? '—' : clock12(minute)
}

/** Minutes after midnight IST, for the chart's time axis. */
export function istMinuteOfDay(iso: string): number | null {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return null
  const [h, m] = IST_TIME.format(at).split(':').map(Number)
  return h * 60 + m
}

const DAY = new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })

/** "Fri, 4 Dec 2026" from "2026-12-04". */
export function formatDay(day: string | null | undefined): string {
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return 'an unknown day'
  return DAY.format(new Date(`${day}T00:00:00Z`))
}

/** "12 s ago", "3 min ago", "2 h ago". */
export function formatAgo(iso: string | null | undefined, now: Date): string {
  if (!iso) return 'never'
  const seconds = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 1000))
  if (!Number.isFinite(seconds)) return 'never'
  if (seconds < 60) return `${seconds} s ago`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`
  return `${Math.floor(seconds / 3600)} h ago`
}

// ---- the /ws/screener channel ----

export type ScreenerWsMessage =
  | { type: 'status'; status: Pick<ScreenerStatus, 'state' | 'detail'> }
  | { type: 'board'; board: { as_of?: string | null; final?: boolean } }

/** Whether a message tells the page something it does not have yet, so it should fetch again.
 * The channel only says that something changed; the REST response stays the one source of what is
 * shown (it alone says whether the board is live). */
export function wsMessageIsNews(
  message: ScreenerWsMessage,
  current: { status: Pick<ScreenerStatus, 'state' | 'detail'>; as_of: string | null; final?: boolean } | null,
): boolean {
  if (current === null) return true
  if (message.type === 'status') {
    return message.status.state !== current.status.state || message.status.detail !== current.status.detail
  }
  if (message.type === 'board') {
    return (message.board.as_of ?? null) !== current.as_of || Boolean(message.board.final) !== Boolean(current.final)
  }
  return false
}
