// The Screener's views (docs/screener/orderblock-analysis.md). One list, read by the section's own
// navigation and by its tests, so a view cannot be linked from one place and missing from another.

export type ScreenerViewId = 'board' | 'chart' | 'overview' | 'journal' | 'method'

export type ScreenerView = {
  id: ScreenerViewId
  label: string
  href: string
  /** One line under the page title: what the view is for. */
  summary: string
}

export const SCREENER_VIEWS: readonly ScreenerView[] = [
  {
    id: 'board',
    label: 'Liquidity Board',
    href: '/screener',
    summary: 'F&O stocks ranked by intraday strength, bullish and bearish, refreshed every minute.',
  },
  {
    id: 'chart',
    label: 'Order Block Chart',
    href: '/screener/chart',
    summary: "One stock's minute candles with its order blocks, liquidity levels, support and resistance.",
  },
  {
    id: 'overview',
    label: 'Market Overview',
    href: '/screener/overview',
    summary: 'Every F&O stock at once: its move, its strength, breadth, and the sectors leading and lagging.',
  },
  {
    id: 'journal',
    label: 'Journal',
    href: '/screener/journal',
    summary: 'Trades you write down, each with where the stock stood on the board when you entered, and a P&L calendar.',
  },
  {
    id: 'method',
    label: 'Method',
    href: '/screener/method',
    summary: 'How every number on these pages is worked out, where the data comes from, and its limits.',
  },
]

/** The view a path belongs to; the board for the section's own root, null outside the section. */
export function screenerViewFor(pathname: string): ScreenerView | null {
  const path = pathname.replace(/\/+$/, '') || '/'
  if (path !== '/screener' && !path.startsWith('/screener/')) return null
  // Longest href first, so /screener/chart is not taken for /screener.
  const byLength = [...SCREENER_VIEWS].sort((a, b) => b.href.length - a.href.length)
  return byLength.find((view) => path === view.href || path.startsWith(`${view.href}/`)) ?? null
}
