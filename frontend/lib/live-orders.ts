import type { LiveOrder, LiveOrderStatus } from './api'

// Live mode's orders (backend/src/orchestrator/live.py): the words that approve one, compared the
// way the server compares them, and how each ticket's state is said. The server checks the words
// again: this only keeps the button honest.

export function normalisedWords(text: string): string {
  return text.toUpperCase().replace(/[“”"]/g, '').split(/\s+/).filter(Boolean).join(' ')
}

export function wordsMatch(typed: string, phrase: string): boolean {
  const said = normalisedWords(typed)
  return said !== '' && said === normalisedWords(phrase)
}

/** Whole seconds until it expires (never below 0), or null when it does not expire. */
export function secondsLeft(order: Pick<LiveOrder, 'expires_at'>, now: number): number | null {
  if (!order.expires_at) return null
  return Math.max(0, Math.floor((Date.parse(order.expires_at) - now) / 1000))
}

export function countdown(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

export const STATUS_WORDS: Record<LiveOrderStatus, string> = {
  waiting: 'Waiting for your yes',
  approved: 'Approved, being sent',
  submitted: 'At the broker',
  filled: 'Filled',
  rejected: 'Rejected by the broker',
  cancelled: 'Cancelled at the broker',
  failed: 'Not sent',
  expired: 'Expired, not sent',
  declined: 'Declined, not sent',
  dry_run: 'Dry run: every check passed, not sent',
  unknown: 'No answer from the broker yet',
}

const KIND_WORDS: Record<LiveOrder['kind'], string> = { entry: '', exit: 'Exit: ', stop: 'Stop: ' }

/** What a ticket is for: "Stop: Sell 44 SBIN". */
export function whatFor(order: Pick<LiveOrder, 'kind' | 'side' | 'quantity' | 'symbol'>): string {
  return `${KIND_WORDS[order.kind]}${order.side === 'buy' ? 'Buy' : 'Sell'} ${order.quantity} ${order.symbol}`
}

/** One line on what happened to a ticket that is no longer waiting. */
export function outcome(order: LiveOrder): string {
  const what = STATUS_WORDS[order.status]
  if (order.status === 'filled' && order.fill_price !== null) {
    const part = order.filled_quantity !== null && order.filled_quantity < order.quantity ? `, ${order.filled_quantity} of ${order.quantity}` : ''
    return `${what} at ₹${order.fill_price.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${part}`
  }
  if (order.status === 'submitted' && order.broker_name) return `${what} (${order.broker_name})`
  if (order.reason && ['failed', 'rejected', 'cancelled', 'unknown'].includes(order.status)) return `${what}: ${order.reason}`
  if (order.status === 'declined' && order.decided_by) return `${what} by ${order.decided_by}`
  return what
}

/** Waiting entries first (soonest to expire first), then the rest, newest first. */
export function ordered(orders: LiveOrder[]): { waiting: LiveOrder[]; done: LiveOrder[] } {
  const waiting = orders
    .filter((o) => o.status === 'waiting')
    .sort((a, b) => (a.expires_at ?? '').localeCompare(b.expires_at ?? ''))
  const done = orders.filter((o) => o.status !== 'waiting').sort((a, b) => b.created_at.localeCompare(a.created_at))
  return { waiting, done }
}
