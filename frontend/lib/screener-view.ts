// The pages that show the Screener's figures (docs/screener/orderblock-analysis.md): what each is called
// and the line under its title. They are in the sidebar's lists by lib/nav.ts; this is read by the frame
// that gives each of them its title and the analytics-not-advice notice.

export type ScreenerViewId = 'board' | 'overview' | 'stock' | 'method' | 'journal'

export type ScreenerView = {
  id: ScreenerViewId
  label: string
  href: string
  /** One line under the page title: what the page is for. */
  summary: string
}

export const SCREENER_VIEWS: readonly ScreenerView[] = [
  {
    id: 'board',
    label: 'Boards',
    href: '/markets',
    summary: 'F&O stocks ranked by strength, rising and falling, worked out every minute of the session.',
  },
  {
    id: 'overview',
    label: 'Overview',
    href: '/markets/overview',
    summary: 'The whole market at once: how nervous it is, how many stocks rise and fall, and which sectors lead.',
  },
  {
    id: 'stock',
    label: 'Stock',
    href: '/markets/stock',
    summary: 'One stock in one place: its chart, levels, indicators, option chain and results.',
  },
  {
    id: 'method',
    label: 'How it works',
    href: '/markets/method',
    summary: 'How every number on these pages is worked out, where the data comes from, and its limits.',
  },
  {
    id: 'journal',
    label: 'My trades',
    href: '/trades/mine',
    summary: 'Trades you write down, each with where the stock stood on the board when you entered, and a P&L calendar.',
  },
]

/** The page a path belongs to; null for a path that shows none of the Screener's figures. */
export function screenerViewFor(pathname: string): ScreenerView | null {
  const path = pathname.replace(/\/+$/, '') || '/'
  // Longest href first, so /markets/stock is not taken for /markets.
  const byLength = [...SCREENER_VIEWS].sort((a, b) => b.href.length - a.href.length)
  return byLength.find((view) => path === view.href || path.startsWith(`${view.href}/`)) ?? null
}
