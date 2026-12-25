import { expect, test } from '@playwright/test'
import type { BrokerCredentialStatus } from '../lib/api'
import { brokerName, brokerState } from '../lib/broker-state'
import { limitProblem, limitText, typedNumber } from '../lib/risk-limits'

// Settings > Risk limits and Brokers: the words, worked out by hand. No browser, no backend.

test.describe('a risk limit', () => {
  test('reads as a person says it', () => {
    expect(limitText(500000, '₹')).toBe('₹5,00,000')
    expect(limitText(15, '%')).toBe('15%')
    expect(limitText(0.5, '%')).toBe('0.5%')
    expect(limitText(100, 'ms')).toBe('100 ms')
    expect(limitText(3, '')).toBe('3')
  })

  test('is typed with or without its signs, and nothing else is a number', () => {
    expect(typedNumber('₹5,00,000')).toBe(500000)
    expect(typedNumber(' 9.5% ')).toBe(9.5)
    for (const text of ['', 'soon', '-5', '1e3', '5 lakh']) expect(typedNumber(text), text).toBeNull()
  })

  test('outside its range is refused in its own unit', () => {
    const drawdown = { minimum: 0.5, maximum: 100, unit: '%' }
    expect(limitProblem(drawdown, 9)).toBeNull()
    expect(limitProblem(drawdown, 0.1)).toBe('It must be 0.5% to 100%.')
    expect(limitProblem(drawdown, null)).toBe('Type a number.')
  })
})

test.describe('a broker', () => {
  const now = new Date('2026-12-28T04:00:00Z') // Monday, 9:30 AM in India
  const status = (over: Partial<BrokerCredentialStatus> = {}): BrokerCredentialStatus => ({
    broker: 'zerodha', configured: true, token_status: 'valid', token_expires_at: '2026-12-29T00:30:00Z', redirect_uri: null, token_duration: null, ...over,
  })

  test('is signed in until a time said the way a person would', () => {
    expect(brokerState(status(), now)).toEqual({ tone: 'up', tag: 'Signed in', words: 'Until about 6:00 AM tomorrow.', signedIn: true })
    expect(brokerState(status({ token_expires_at: null }), now).words).toBe('Prices are coming in.')
  })

  test('that is refusing the sign-in is not signed in, whatever the clock says', () => {
    const refused = brokerState(status({ feed_rejected_at: '2026-12-28T03:50:00Z', feed_rejection_status: 403 }), now)
    expect(refused).toEqual({
      tone: 'down',
      tag: 'Refused',
      words: 'Zerodha refused the saved sign-in at 9:20 AM today (HTTP 403), so no prices are coming in. Sign in again to fix it.',
      signedIn: false,
    })
  })

  test('says what is missing: a sign-in, or its key', () => {
    expect(brokerState(status({ token_status: 'expired', token_expires_at: '2026-12-24T00:30:00Z' }), now).words).toBe('The last sign-in ended at 6:00 AM on 24 Dec 2026.')
    expect(brokerState(status({ configured: false }), now).tag).toBe('Not set up')
    expect(brokerName('upstox')).toBe('Upstox')
    expect(brokerName('dhan')).toBe('Dhan')
  })
})
