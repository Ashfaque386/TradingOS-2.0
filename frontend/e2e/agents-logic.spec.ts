import { expect, test } from '@playwright/test'
import { checksSummary, decisionTitle, filtersFor, initialsOf, stateOf, teamOf } from '../lib/agents'
import type { AgentHeartbeatEntry, AgentSummary } from '../lib/api'
import { overrideWords, skillName, withSkillNames } from '../lib/gateway-edit'

// The team as the Team page shows it (lib/agents.ts). No browser, no backend.

const agent = (display_name: string, department: string, over: Partial<AgentSummary> = {}) =>
  ({ agent_id: display_name.toLowerCase(), display_name, department, enabled: true, worked_today: 0, daily_task: null, ...over }) as AgentSummary

const team = [
  agent('CEO', 'Executive', { daily_task: 'Leads the meeting', worked_today: 3 }),
  agent('Astrologer', 'A new department'),
  agent('Risk Manager', 'Risk & Governance', { daily_task: 'Checks every trade' }),
  agent('DCF', 'Fundamental Research', { enabled: false, worked_today: 2 }),
]

test('an agent has worked only when today\'s log says so', () => {
  expect(team.map(stateOf)).toEqual(['worked', 'on-request', 'idle', 'off'])
})

test('the filters say how many each keeps, and Off is offered only when someone is', () => {
  expect(filtersFor(team).map((f) => f.label)).toEqual(['Everyone 4', 'Worked today 1', 'Has a daily task 2', 'When asked 1', 'Off 1'])
  expect(filtersFor(team.slice(0, 3)).map((f) => f.id)).toEqual(['all', 'worked', 'daily', 'on-request'])
})

test('the team is listed by department, a department it has not heard of last', () => {
  const names = (...args: Parameters<typeof teamOf>) => teamOf(...args).map((d) => [d.department, ...d.agents.map((a) => a.display_name)])
  expect(names(team, 'all', '')).toEqual([['Executive', 'CEO'], ['Risk & Governance', 'Risk Manager'], ['Fundamental Research', 'DCF'], ['A new department', 'Astrologer']])
  expect(names(team, 'all', ' TRADE ')).toEqual([['Risk & Governance', 'Risk Manager']]) // by what it does
  expect(names(team, 'daily', '')).toEqual([['Executive', 'CEO'], ['Risk & Governance', 'Risk Manager']])
  expect(names(team, 'worked', 'risk')).toEqual([])
})

test('two letters stand for an agent with no emoji', () => {
  expect(['Risk Manager', 'CEO', 'CEO Agent', 'News Agent', 'F&O Analyst', 'X', ''].map(initialsOf)).toEqual(['RM', 'CE', 'CE', 'NE', 'FO', 'X', '?'])
})

test('a decision and a skill are named in words, and one nobody has named yet still reads', () => {
  expect(decisionTitle('plan', 'day')).toBe('The day’s plan')
  expect(decisionTitle('risk_gate', 'not_run')).toBe('Risk gate: not run')
  expect(withSkillNames('It may use 1 skill: market-data-read.')).toBe('It may use 1 skill: Latest price.')
  expect(withSkillNames('Nothing to change.')).toBe('Nothing to change.')
})

test('the self-checks in a sentence', () => {
  const check = (status: string) => ({ status, checked_at: '2026-12-25T03:03:00Z' }) as AgentHeartbeatEntry
  expect(checksSummary([check('ok'), check('ok')])).toBe('2 self-checks, all fine. The last was 25 Dec 2026, 8:33 AM.')
  expect(checksSummary([check('ok'), check('alert')])).toBe('2 self-checks, 1 raised an alert. The last was 25 Dec 2026, 8:33 AM.')
  expect(checksSummary([])).toBe('')
})

test('a skill and an agent\'s own configuration are said in words', () => {
  expect([skillName('market-data-read'), skillName('some-new-skill')]).toEqual([skillName('market-data-read'), 'Some new skill'])
  expect(skillName('market-data-read')).not.toContain('-')
  expect(overrideWords({ enabled: false })).toBe('switched off')
  expect(overrideWords({ heartbeatEnabled: true, heartbeatIntervalMinutes: 10, skills: [] })).toBe('heartbeat every 10 minutes; no skills')
  expect(overrideWords({})).toBe('a name or look of its own')
})
