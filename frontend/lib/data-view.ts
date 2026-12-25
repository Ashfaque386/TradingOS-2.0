// What System > Data is showing, kept in its address (`/system/data?tab=freshness&symbol=RELIANCE`)
// so a reload, a bookmark or a link lands on the same view. Anything in the address that is not a view the
// page knows is ignored, not obeyed. The views this page once had for one stock, the market pulse and the
// connections are on Markets > Stock, Markets > Overview and System > Health; next.config.mjs sends their
// old addresses there.

import { isSymbol } from './stock-view'

export const DATA_TABS = ['datalake', 'freshness', 'holidays', 'macro', 'brokers'] as const
export type DataTab = (typeof DATA_TABS)[number]

export interface DataView {
  tab: DataTab
  /** The share the Freshness view shows; null until one is chosen. */
  symbol: string | null
  /** The year the Holidays view shows. */
  year: number
}

export function viewFromQuery(search: string, thisYear: number): DataView {
  const params = new URLSearchParams(search)
  const tab = params.get('tab')
  const symbol = params.get('symbol')
  const year = Number(params.get('year'))
  return {
    tab: (DATA_TABS as readonly string[]).includes(tab ?? '') ? (tab as DataTab) : 'datalake',
    symbol: symbol !== null && isSymbol(symbol) ? symbol.trim().toUpperCase() : null,
    year: Number.isInteger(year) && year >= 2000 && year <= 2100 ? year : thisYear,
  }
}

/** `?tab=holidays&year=2027`, or an empty string for the view the page opens on. */
export function viewToQuery(view: DataView, thisYear: number): string {
  const params = new URLSearchParams()
  if (view.tab !== 'datalake') params.set('tab', view.tab)
  if (view.symbol && view.tab === 'freshness') params.set('symbol', view.symbol)
  if (view.tab === 'holidays' && view.year !== thisYear) params.set('year', String(view.year))
  const text = params.toString()
  return text ? `?${text}` : ''
}
