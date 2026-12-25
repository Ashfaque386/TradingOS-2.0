// What a broker's status says about quotes that were answered and not acted on. Pure: no React, no
// network, no clock (e2e/broker-quotes-logic.spec.ts).

import type { BrokerCredentialStatus } from './api'
import { momentShort } from './format'

/** One line about the quotes this broker answered that were refused (their exchange stamp was from a
 * previous day, or older than the limit), or `null` when none were. */
export function describeQuoteRefusals(
  status: Pick<
    BrokerCredentialStatus,
    'quotes_refused_count' | 'quotes_refused_last_symbol' | 'quotes_refused_last_reason' | 'quotes_refused_last_at'
  >,
): string | null {
  const count = status.quotes_refused_count ?? 0
  if (count <= 0) return null
  const noun = count === 1 ? 'price' : 'prices'
  const latest = [
    status.quotes_refused_last_symbol,
    status.quotes_refused_last_at ? `on ${momentShort(status.quotes_refused_last_at)}` : null,
  ]
    .filter(Boolean)
    .join(' ')
  const why = status.quotes_refused_last_reason ? `: ${status.quotes_refused_last_reason}` : ''
  return `${count} ${noun} not used since the last sign-in${latest ? `, the latest ${latest}` : ''}${why}. Nothing trades on a price that is not used.`
}
