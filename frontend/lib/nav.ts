import type { Role } from './api'
import { type Action, can } from './permissions'

// Where everything is: the sections in the sidebar and the pages under each. The sidebar, the page
// tabs, the phone's bar and search all read this one list, so a page cannot be in one and missing
// from another. lib/old-addresses.json says where the addresses used before 24 December 2026 went.

export type SectionId = 'today' | 'trades' | 'markets' | 'strategy' | 'agents' | 'system' | 'settings'

export type NavTarget = {
  label: string
  href: string
  /** Other words a person might search for, including what the page used to be called. */
  keywords: string
  section: SectionId
  /** The call the page is built on; a role that may not make it is not offered the page. */
  requires?: Action
}

/** The sections, in the order the sidebar shows them. */
export const SECTIONS: readonly { id: SectionId; label: string }[] = [
  { id: 'today', label: 'Today' },
  { id: 'trades', label: 'Trades' },
  { id: 'markets', label: 'Markets' },
  { id: 'strategy', label: 'Strategy' },
  { id: 'agents', label: 'Agents' },
  { id: 'system', label: 'System' },
  { id: 'settings', label: 'Settings' },
]

/** What a phone's bar has room for; the rest is behind its More button. */
export const PHONE_SECTIONS: readonly SectionId[] = ['today', 'trades', 'markets', 'strategy']

export const NAV_TARGETS: readonly NavTarget[] = [
  { label: 'Today', href: '/', section: 'today', keywords: 'home overview orchestrator trading day decisions watchlist replay kill switch' },
  { label: 'Journal', href: '/trades', section: 'trades', keywords: 'trades playbooks orchestrator p&l profit loss calendar equity curve daily weekly win rate r multiple' },
  { label: 'Portfolio', href: '/trades/portfolio', section: 'trades', keywords: 'book exposure open trades margin paper live' },
  { label: 'My trades', href: '/trades/mine', section: 'trades', keywords: 'my own notes diary screener journal write down' },
  { label: 'Reports', href: '/trades/reports', section: 'trades', keywords: 'investor reports weekly monthly performance download markdown' },
  { label: 'Boards', href: '/markets', section: 'markets', keywords: 'screener scanner liquidity board strength bullish bearish f&o' },
  { label: 'Overview', href: '/markets/overview', section: 'markets', keywords: 'market overview pulse india vix volatility sectors sector indices global breadth map' },
  { label: 'Stock', href: '/markets/stock', section: 'markets', keywords: 'order block chart candles liquidity levels support resistance technical indicators sma ema rsi macd bollinger option chain expiry strike open interest fundamentals results valuation p/e earnings' },
  { label: 'How it works', href: '/markets/method', section: 'markets', keywords: 'method screener score formula documentation' },
  { label: 'Playbooks', href: '/strategy', section: 'strategy', keywords: 'orb opening range order block sweep rules stop record settings limits' },
  { label: 'Research', href: '/strategy/research', section: 'strategy', keywords: 'playbook research study walk-forward variants proposals approve reject off-day target stop buffer edge' },
  { label: 'Backtests', href: '/strategy/backtests', section: 'strategy', keywords: 'backtest monte carlo equity' },
  { label: 'Team', href: '/agents', section: 'agents', keywords: 'agent fleet agents org tree who worked today' },
  { label: 'Chat', href: '/agents/chat', section: 'agents', keywords: 'ceo agent conversation ask' },
  { label: 'Memory', href: '/agents/memory', section: 'agents', keywords: 'agent memory remember embedding qdrant ollama search forget' },
  { label: 'Setup', href: '/agents/setup', section: 'agents', keywords: 'agent gateway config skill marketplace skills grant versions history rollback heartbeat defaults' },
  { label: 'Health', href: '/system', section: 'system', keywords: 'mission control alerts tasks runs scheduled jobs activity connections providers brokers models vitals' },
  { label: 'Data', href: '/system/data', section: 'system', keywords: 'market analysis data lake freshness downloads pipelines holidays calendar trading days macro rbi cpi iip economic broker check' },
  { label: 'Go live', href: '/system/go-live', section: 'system', keywords: 'real money sign-off queue approve approval checklist readiness first session live trading' },
  { label: 'Audit log', href: '/system/audit', section: 'system', keywords: 'audit hash chain integrity', requires: 'GET /api/v1/audit/entries' },
  { label: 'Settings', href: '/settings', section: 'settings', keywords: 'config credentials brokers risk limits operating values backups users security' },
]

/** The pages this role may use: the Audit log, for one, is for the auditor and the administrator. */
export function navFor(role: Role | null | undefined): readonly NavTarget[] {
  return NAV_TARGETS.filter((target) => !target.requires || can(role, target.requires))
}

export function sectionLabel(id: SectionId): string {
  return SECTIONS.find((section) => section.id === id)!.label
}

/** The page a path belongs to: the longest href it starts with ('/' only for the root). */
export function targetFor(pathname: string): NavTarget | undefined {
  return NAV_TARGETS.filter((target) =>
    target.href === '/' ? pathname === '/' : pathname === target.href || pathname.startsWith(`${target.href}/`),
  ).sort((a, b) => b.href.length - a.href.length)[0]
}

/** The section a path is in; Today for a path no page claims. */
export function sectionFor(pathname: string): SectionId {
  return targetFor(pathname)?.section ?? 'today'
}
