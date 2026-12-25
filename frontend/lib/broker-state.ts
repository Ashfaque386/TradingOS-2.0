// Whether a broker is signed in, in words: what the Settings page says at the top of each one. Pure: the
// time now is passed in (e2e/settings-logic.spec.ts).

import type { BrokerCredentialStatus } from './api'
import { todayInIndia } from './dates'
import { momentShort } from './format'
import { whenWords } from './holidays'

const NAMES: Record<string, string> = { zerodha: 'Zerodha', upstox: 'Upstox' }

export function brokerName(id: string): string {
  return NAMES[id] ?? id.charAt(0).toUpperCase() + id.slice(1)
}

/** `6:00 AM tomorrow`, `9:31 AM today`; the whole date for any other day. */
export function momentNear(iso: string, now: Date): string {
  const [day, clock] = momentShort(iso).split(', ')
  if (!clock) return day
  const near = whenWords(todayInIndia(new Date(iso)), todayInIndia(now))
  return near === 'today' || near === 'tomorrow' || near === 'yesterday' ? `${clock} ${near}` : `${clock} on ${day}`
}

export type BrokerState = { tone: 'up' | 'warn' | 'down' | ''; tag: string; words: string; signedIn: boolean }

/** What the broker itself last said beats the clock: a sign-in that should still hold but is being
 * refused is not one. */
export function brokerState(status: BrokerCredentialStatus, now: Date): BrokerState {
  const name = brokerName(status.broker)
  if (!status.configured) return { tone: '', tag: 'Not set up', words: 'Add its key and secret below, then sign in.', signedIn: false }
  if (status.feed_rejected_at) {
    return {
      tone: 'down',
      tag: 'Refused',
      words: `${name} refused the saved sign-in at ${momentNear(status.feed_rejected_at, now)} (HTTP ${status.feed_rejection_status}), so no prices are coming in. Sign in again to fix it.`,
      signedIn: false,
    }
  }
  if (status.token_status === 'valid') {
    return { tone: 'up', tag: 'Signed in', words: status.token_expires_at ? `Until about ${momentNear(status.token_expires_at, now)}.` : 'Prices are coming in.', signedIn: true }
  }
  if (status.token_status === 'expired') {
    return { tone: 'warn', tag: 'Signed out', words: status.token_expires_at ? `The last sign-in ended at ${momentNear(status.token_expires_at, now)}.` : 'The last sign-in has ended.', signedIn: false }
  }
  return { tone: 'warn', tag: 'Signed out', words: 'Its key is saved. Sign in to start reading prices.', signedIn: false }
}
