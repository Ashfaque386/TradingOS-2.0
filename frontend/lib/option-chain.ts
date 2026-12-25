// The live option chain: which strikes are worth seeing first. No React, no network.

import type { LiveOptionChainEntry } from './api'

/** The `each` strikes either side of the money, in the order given; all of them when the money is not known. */
export function nearTheMoney(entries: LiveOptionChainEntry[], atm: number | null, each = 10): LiveOptionChainEntry[] {
  const at = atm === null ? -1 : entries.findIndex((e) => e.strike === atm)
  return at < 0 ? entries : entries.slice(Math.max(0, at - each), at + each + 1)
}
