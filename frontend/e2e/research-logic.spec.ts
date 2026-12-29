import { expect, test } from '@playwright/test'
import type { ResearchIdea, ResearchRange, ResearchScore } from '../lib/api'
import { MINUS } from '../lib/format'
import { boundOf, costWords, draftOf, ideaOutcome, progressWords, rangeProblem, rangeWords, rankedVariants, settingName, settingValue, studyHeadline, studyReason, variantWords } from '../lib/research'

// The evening study in words (lib/research.ts). No browser, no backend.

const score = (trades: number, avg_r: number | null, over: Partial<ResearchScore> = {}) => ({ trades, avg_r, ...over }) as ResearchScore

test('the reason stands on its own under the headline that says no change is proposed', () => {
  expect(studyReason('No change is proposed: a change must do best on the earlier days.')).toBe('A change must do best on the earlier days.')
})

test('variants are ranked by their average result; one that never traded goes last, and a tie favours today\'s settings', () => {
  const rows = rankedVariants({ 'target 2.5R': score(40, -0.1), current: score(63, -0.1), 'minimum edge 0': score(3, 0.4), never: score(0, null) })
  expect(rows.map((r) => [r.name, r.current, r.few])).toEqual([
    ['minimum edge 0', false, true], ['current', true, false], ['target 2.5R', false, false], ['never', false, true],
  ])
})

test('a variant and a setting read as words, with a real minus', () => {
  expect(['current', 'minimum edge -5', 'without order-block retest'].map(variantWords)).toEqual(['Current settings', `Minimum edge ${MINUS}5`, 'Without order-block retest'])
  expect([settingValue(null), settingValue(-5), settingValue(1.5)]).toEqual(['off', `${MINUS}5`, '1.5'])
})

test('what a study came to', () => {
  const study = (n: number) => ({ proposals: Array.from({ length: n }) }) as Parameters<typeof studyHeadline>[0]
  expect([0, 1, 3].map((n) => studyHeadline(study(n)))).toEqual(['No change is proposed', 'One change is proposed', '3 changes are proposed'])
})

test('whether the costs are the problem', () => {
  expect(costWords(score(50, -0.2, { gross_r: -0.05, cost_r: 0.15 }))).toContain('lose before costs')
  expect(costWords(score(50, -0.05, { gross_r: 0.1, cost_r: 0.15 }))).toContain('the costs take more than that')
  expect(costWords(score(50, 0.2, { gross_r: 0.35, cost_r: 0.15 }))).toBe('The trades make more than their costs.')
  expect(costWords(score(0, null))).toBeNull() // a study from before the costs were kept apart
})

test('every setting the research may change has a name, and its choices are words', () => {
  for (const key of ['target_r', 'stop_buffer_atr', 'min_edge', 'min_expected_r', 'max_cost_r', 'min_stop_pct', 'max_position_pct', 'skip_playbook', 'allow_short', 'instrument', 'index_instrument']) {
    expect(settingName(`orchestrator_${key}`)).not.toContain('orchestrator_')
  }
  expect(['cash', 'skip', 'fits', 'ob_retest', 'options', 'on'].map(settingValue)).toEqual(['shares', 'left out', 'whatever fits', 'order-block retest', 'options', 'on'])
})

test('how far a running study is', () => {
  expect(progressWords({ params: {} })).toContain('finding the setups')
  expect(progressWords({ params: { progress: { what: 'steps', played: 12, of: 60 } } })).toContain('one step either way: day 12 of 60')
  expect(progressWords({ params: { progress: { what: 'ideas', played: 3, of: 60 } } })).toContain('The AI’s own ideas are being played now: day 3 of 60')
})

const idea = (over: Partial<ResearchIdea>) => ({ name: 'target 1.8R', key: 'target_r', value: 1.8, why: 'w', refused: null, ...over }) as ResearchIdea

test('what became of an idea is judged on the days the AI was not shown, and few trades say nothing', () => {
  const outcome = (its: ResearchScore | undefined, now?: ResearchScore) => ideaOutcome(idea({ unseen: its, current_unseen: now })).word
  expect(outcome(score(40, 0.2), score(38, 0.05))).toBe('Better than your settings')
  expect(outcome(score(40, 0.01), score(38, 0.05))).toBe('Worse than your settings')
  expect(outcome(score(40, 0.051), score(38, 0.05))).toBe('The same as your settings')
  expect(outcome(score(4, 0.9), score(38, 0.05))).toBe('Too few trades to say')
  expect(outcome(score(0, null), score(38, 0.05))).toBe('No trades')
  expect(ideaOutcome(idea({ refused: 'outside the range set for it' })).word).toBe('Not tried: outside the range set for it')
})

const range = (over: Partial<ResearchRange>) => ({ key: 'min_edge', setting: 's', label: 'Minimum edge', unit: 'points', choices: [], minimum: -100, maximum: 100, risk_limit: false, on: true, low: -10, high: 20, ...over }) as ResearchRange

test('a range is checked before it is sent, and reads as words', () => {
  const why = (low: string, high: string, over: Partial<ResearchRange> = {}) => rangeProblem(range(over), { on: true, low, high })
  expect(why('-5', '5')).toBeNull()
  expect(why(`${MINUS}5`, '5')).toBeNull()
  expect(why('', '5')).toBe('Type a number in both boxes.')
  expect(why('1e3', '5')).toBe('Type a number in both boxes.')
  expect(why('5', '5')).toBe('The lowest must be under the highest.')
  expect(why('5', '40', { minimum: 1, maximum: 25 })).toBe('It must stay within 1 to 25.')
  expect(why('', '', { choices: ['Shares', 'Futures'] })).toBeNull()
  expect([boundOf(' 1.5 '), boundOf('two')]).toEqual([1.5, null])
  expect(rangeWords(range({}))).toBe(`${MINUS}10 to 20 points`)
  expect(rangeWords(range({ unit: '%', low: 5, high: 25 }))).toBe('5 to 25%')
  expect([rangeWords(range({ on: false })), rangeWords(range({ choices: ['On', 'Off'] }))]).toEqual(['Not tried', 'Every choice'])
  expect(draftOf(range({ low: null, high: null }))).toEqual({ on: true, low: '', high: '' })
})
