// Markets > Stock: which stock and which of its parts the address asks for, and finding a stock by its
// name or its symbol. No React, no network. Anything in the address the page does not know is ignored.

import type { FoUnderlying } from './api'

export const STOCK_TABS = ['levels', 'indicators', 'options', 'results'] as const
export type StockTab = (typeof STOCK_TABS)[number]

// A listed share's symbol: letters, digits and the few marks one can hold (M&M, BAJAJ-AUTO).
const SYMBOL = /^[A-Za-z0-9&_.-]{1,32}$/

/** Whether `text` can be opened as a symbol, whether or not any list holds it (the data lake can hold
 * prices for one the lists do not). */
export function isSymbol(text: string): boolean {
  return SYMBOL.test(text.trim())
}

export interface StockAddress {
  /** Upper-cased; empty when none is asked for, or what is asked for is no symbol. */
  symbol: string
  /** What was typed when it is no symbol, so the page can say so; empty otherwise. */
  refused: string
  tab: StockTab
}

export function stockFromQuery(search: string): StockAddress {
  const params = new URLSearchParams(search)
  const raw = (params.get('symbol') ?? '').trim()
  const view = params.get('view')
  const known = isSymbol(raw)
  return {
    symbol: known ? raw.toUpperCase() : '',
    refused: known ? '' : raw.slice(0, 40),
    tab: (STOCK_TABS as readonly string[]).includes(view ?? '') ? (view as StockTab) : 'levels',
  }
}

/** `/markets/stock?symbol=M%26M&view=options`; nothing for the part the page opens on. */
export function stockHref(symbol: string, tab: StockTab = 'levels'): string {
  const params = new URLSearchParams()
  if (symbol) params.set('symbol', symbol)
  if (tab !== 'levels') params.set('view', tab)
  const query = params.toString()
  return `/markets/stock${query ? `?${query}` : ''}`
}

export interface StockChoice {
  symbol: string
  /** The company; empty when only the symbol is known. */
  name: string
  /** `Private Sector Bank`, `Index`; empty when none is recorded. */
  kind: string
}

/** Every stock that can be picked: NSE's F&O list with its names, then any the board screens beyond it. */
export function stockChoices(listed: Pick<FoUnderlying, 'symbol' | 'name' | 'kind' | 'sector'>[], screened: string[]): StockChoice[] {
  const out = listed.map((u) => ({ symbol: u.symbol, name: u.name === u.symbol ? '' : companyName(u.name), kind: u.kind === 'index' ? 'Index' : (u.sector ?? '') }))
  const have = new Set(out.map((c) => c.symbol))
  return [...out, ...screened.filter((s) => !have.has(s)).map((symbol) => ({ symbol, name: '', kind: '' }))]
}

/** The choices a person means by `typed`: the symbol itself, symbols starting with it, names with a word
 * starting with it, then anything holding it. */
export function findChoices(choices: StockChoice[], typed: string, most = 8): StockChoice[] {
  const q = typed.trim().toLowerCase()
  if (!q) return []
  const rank = (c: StockChoice): number => {
    const symbol = c.symbol.toLowerCase()
    const name = c.name.toLowerCase()
    if (symbol === q) return 0
    if (symbol.startsWith(q)) return 1
    if (name.startsWith(q)) return 2
    if (name.split(/[\s&.()-]+/).some((word) => word.startsWith(q))) return 3
    return symbol.includes(q) || name.includes(q) ? 4 : 5
  }
  return choices
    .map((choice) => ({ choice, at: rank(choice) }))
    .filter((c) => c.at < 5)
    .sort((a, b) => a.at - b.at || a.choice.symbol.localeCompare(b.choice.symbol))
    .slice(0, most)
    .map((c) => c.choice)
}

const INITIALS = new Set('ABB AMC APL AU BHEL BSE DLF FPI GAIL GE GIC HCL ICICI ITC JSW KEI LIC NBCC PI REC RBL SBI SEZ UPL'.split(' '))

/** NSE writes its names in capitals: `HDFC BANK LTD` reads better as `HDFC Bank Ltd`. */
export function companyName(raw: string): string {
  if (raw !== raw.toUpperCase()) return raw
  return raw
    .split(/([\s&().-]+)/)
    .map((word, i) => {
      if (i > 0 && (word === 'AND' || word === 'OF' || word === 'THE')) return word.toLowerCase()
      if (INITIALS.has(word) || (/^[A-Z]{2,4}$/.test(word) && !/[AEIOUY]/.test(word) && word !== 'LTD')) return word
      return word.charAt(0) + word.slice(1).toLowerCase()
    })
    .join('')
}
