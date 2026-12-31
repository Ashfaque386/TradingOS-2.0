import type { AgentHeartbeatEntry, AgentSummary } from './api'
import { many, momentShort } from './format'

// The team as the Team page shows it: who worked today, who has a daily task, who waits to be asked,
// grouped by department. The roster itself is the server's (src/gateway/roster.py).

export type AgentState = 'worked' | 'idle' | 'on-request' | 'off'

/** From what the agent really did: one that is switched on has not "worked" until today's log says so. */
export function stateOf(agent: Pick<AgentSummary, 'enabled' | 'worked_today' | 'daily_task'>): AgentState {
  if (!agent.enabled) return 'off'
  if (agent.worked_today > 0) return 'worked'
  return agent.daily_task ? 'idle' : 'on-request'
}

export const STATE_WORDS: Record<AgentState, string> = {
  worked: 'Worked today',
  idle: 'Nothing yet today',
  'on-request': 'Works when asked',
  off: 'Switched off',
}

export type TeamFilter = 'all' | 'worked' | 'daily' | 'on-request' | 'off'

const FILTERS: { id: TeamFilter; label: string; keep: (agent: AgentSummary) => boolean }[] = [
  { id: 'all', label: 'Everyone', keep: () => true },
  { id: 'worked', label: 'Worked today', keep: (a) => stateOf(a) === 'worked' },
  { id: 'daily', label: 'Has a daily task', keep: (a) => a.enabled && a.daily_task !== null },
  { id: 'on-request', label: 'When asked', keep: (a) => stateOf(a) === 'on-request' },
  { id: 'off', label: 'Off', keep: (a) => !a.enabled },
]

/** The filters with how many each keeps; "Off" only when someone is. */
export function filtersFor(agents: AgentSummary[]): { id: TeamFilter; label: string }[] {
  return FILTERS.map(({ id, label, keep }) => ({ id, label: `${label} ${agents.filter(keep).length}`, count: agents.filter(keep).length }))
    .filter((f) => f.id !== 'off' || f.count > 0)
    .map(({ id, label }) => ({ id, label }))
}

const ORDER = ['Executive', 'Portfolio', 'Risk & Governance', 'Market Intelligence', 'Quant', 'Research', 'Fundamental Research', 'Operations']

/** The agents a filter and a search leave, by department. A department this page has not heard of is
 * listed last, never dropped. */
export function teamOf(agents: AgentSummary[], filter: TeamFilter, search: string): { department: string; agents: AgentSummary[] }[] {
  const keep = FILTERS.find((f) => f.id === filter)!.keep
  const words = search.trim().toLowerCase()
  const left = agents.filter((a) => keep(a) && (!words || `${a.display_name} ${a.department} ${a.daily_task ?? ''}`.toLowerCase().includes(words)))
  const place = (department: string) => (ORDER.includes(department) ? ORDER.indexOf(department) : ORDER.length)
  return [...new Set(left.map((a) => a.department))]
    .sort((a, b) => place(a) - place(b) || a.localeCompare(b))
    .map((department) => ({ department, agents: left.filter((a) => a.department === department) }))
}

/** Two letters to stand for an agent that has no emoji of its own. */
export function initialsOf(name: string): string {
  const words = name.replace(/ Agent$/, '').replace(/[^A-Za-z0-9 ]/g, ' ').split(/\s+/).filter(Boolean)
  return (words.length > 1 ? words[0][0] + words[1][0] : (words[0] ?? '?').slice(0, 2)).toUpperCase()
}

const DECISIONS: Record<string, string> = {
  'plan day': 'The day’s plan',
  'summary day': 'The day’s summary',
  'watchlist chosen': 'Stocks chosen',
  'setup range_set': 'Opening range set',
  'setup range_short': 'Opening range incomplete',
  'setup triggered': 'Setup found',
  'signal seen': 'Signal seen',
  'exit_plan set': 'Exit plan set',
  'odds pass': 'Odds good enough',
  'odds skipped': 'Odds too poor',
  'size pass': 'Size worked out',
  'size skipped': 'No size fits',
  'instrument chosen': 'Instrument chosen',
  'risk pass': 'Passed the risk gate',
  'risk blocked': 'Stopped by the risk gate',
  'order filled': 'Order filled',
  'order unknown': 'No answer from the broker yet',
  'stop placed': 'Stop placed at the broker',
  'stop watched': 'No stop at the broker, watched by the app',
  'exit sent': 'Exit sent to the broker',
  'exit held': 'Exit not sent, tried again',
  'exit unknown': 'Exit sent, no answer from the broker yet',
  'exit stop': 'Stopped out',
  'exit target': 'Hit its target',
}

/** What a step in the desk's log came to: `Passed the risk gate`; one without words of its own is `News: watched`. */
export function decisionTitle(step: string, verdict: string): string {
  const name = step.replaceAll('_', ' ')
  return DECISIONS[`${step} ${verdict}`] ?? `${name.charAt(0).toUpperCase()}${name.slice(1)}: ${verdict.replaceAll('_', ' ')}`
}

/** What its recent self-checks came to: `20 self-checks, all fine. The last was 25 Dec 2026, 8:33 AM.` */
export function checksSummary(checks: AgentHeartbeatEntry[]): string {
  if (checks.length === 0) return ''
  const bad = checks.filter((c) => c.status === 'alert').length
  return `${many(checks.length, 'self-check')}, ${bad === 0 ? 'all fine' : `${bad} raised an alert`}. The last was ${momentShort(checks[0].checked_at)}.`
}
