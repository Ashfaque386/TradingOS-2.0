import { expect, test } from '@playwright/test'
import { describeQuoteRefusals } from '../lib/broker-quotes'

// What a broker's status says about refused quotes. No browser, no backend: each case states the answer worked out by hand.

test.describe('what a broker status says about refused quotes', () => {
  const status = (overrides = {}) => ({
    quotes_refused_count: 0,
    quotes_refused_last_symbol: null,
    quotes_refused_last_reason: null,
    quotes_refused_last_at: null,
    ...overrides,
  })

  test('nothing refused says nothing', () => {
    expect(describeQuoteRefusals(status())).toBeNull()
    expect(describeQuoteRefusals({})).toBeNull()
  })

  test('one refusal, with its symbol, time and reason', () => {
    expect(
      describeQuoteRefusals(
        status({
          quotes_refused_count: 1,
          quotes_refused_last_symbol: 'INFY',
          quotes_refused_last_at: '2026-11-02T04:01:00Z',
          quotes_refused_last_reason: 'the exchange stamp (2026-10-30 15:29 IST) is from a previous day',
        }),
      ),
    ).toBe(
      '1 quote refused since the credentials last changed, the latest INFY at 09:31 IST: the exchange stamp (2026-10-30 15:29 IST) is from a previous day. Nothing trades on a refused quote.',
    )
  })

  test('several, with only what is known', () => {
    expect(describeQuoteRefusals(status({ quotes_refused_count: 4 }))).toBe(
      '4 quotes refused since the credentials last changed. Nothing trades on a refused quote.',
    )
  })
})
