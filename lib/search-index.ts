import type { Role } from './api'
import { type Action, can } from './permissions'

export type SectionId = 'today' | 'trades' | 'research' | 'playbooks' | 'system'

export type NavTarget = {
  label: string
  href: string
  keywords: string
  /** Which of the five sections the page sits in (the shell's section bar and page tabs). */
  section: SectionId
  /** The call the page is built on; a role that may not make it is not offered the page. */
  requires?: Action
}

/** The console's five sections, in the order the section bar shows them. */
export const SECTIONS: readonly { id: SectionId; label: string }[] = [
  { id: 'today', label: 'Today' },
  { id: 'trades', label: 'Trades' },
  { id: 'research', label: 'Research' },
  { id: 'playbooks', label: 'Playbooks' },
  { id: 'system', label: 'System' },
]

export type SearchEntity = {
  kind: 'strategy' | 'order' | 'agent'
  name: string
  detail: string
  href: string
}

export const NAV_TARGETS: readonly NavTarget[] = [
  { label: 'Today', href: '/', section: 'today', keywords: 'home overview orchestrator trading day decisions watchlist replay kill switch' },
  { label: 'Playbook trades', href: '/trades', section: 'trades', keywords: 'journal playbooks orchestrator p&l calendar equity curve daily weekly reports win rate r multiple' },
  { label: 'Paper Desk', href: '/paper-trading', section: 'trades', keywords: 'paper trading subscriptions futures options legs costs positions' },
  { label: 'Orders & Trades', href: '/orders', section: 'trades', keywords: 'orders trades ledger fills' },
  { label: 'Portfolio', href: '/portfolio', section: 'trades', keywords: 'allocation recommendations accept reject risk metrics' },
  { label: 'Investor Reports', href: '/investor-reports', section: 'trades', keywords: 'report weekly monthly performance download markdown' },
  { label: 'Playbook research', href: '/research', section: 'research', keywords: 'study walk-forward variants proposals approve reject off-day research target stop buffer edge' },
  { label: 'Market Analysis', href: '/analysis', section: 'research', keywords: 'vix sectors option chain indicators holidays calendar trading days data lake providers' },
  { label: 'Screener', href: '/screener', section: 'research', keywords: 'scanner order block liquidity board strength bullish bearish market overview sectors breadth f&o' },
  { label: 'Backtests', href: '/backtests', section: 'research', keywords: 'backtest monte carlo equity' },
  { label: 'Strategies', href: '/strategies', section: 'playbooks', keywords: 'strategy board review playbook' },
  { label: 'Agent Fleet', href: '/agent-fleet', section: 'playbooks', keywords: 'agents org tree' },
  { label: 'Chat', href: '/chat', section: 'playbooks', keywords: 'ceo agent conversation ask' },
  { label: 'Mission Control', href: '/mission-control', section: 'system', keywords: 'kanban sign-off queue tasks runs jobs' },
  { label: 'Audit Log', href: '/audit', section: 'system', keywords: 'audit hash chain integrity', requires: 'GET /api/v1/audit/entries' },
  { label: 'Settings', href: '/settings', section: 'system', keywords: 'config credentials skills risk limits operating values' },
]

/** The pages this role may use: the Audit Log, for one, is for the auditor and the administrator. */
export function navFor(role: Role | null | undefined): readonly NavTarget[] {
  return NAV_TARGETS.filter((target) => !target.requires || can(role, target.requires))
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
