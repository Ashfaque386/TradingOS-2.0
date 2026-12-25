import { expect, test } from '@playwright/test'
import type { ResearchScore } from '../lib/api'
import { MINUS } from '../lib/format'
import { costWords, rankedVariants, settingValue, studyHeadline, studyReason, variantWords } from '../lib/research'

// The evening study in words (lib/research.ts). No browser, no backend.

const score = (trades: number, avg_r: number | null, over: Partial<ResearchScore> = {}) => ({ trades, avg_r, ...over }) as ResearchScore

test('the reason stands on its own under the headline that says no change is proposed', () => {
  expect(studyReason('No change is proposed: no variant beat the current settings.')).toBe('No variant beat the current settings.')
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
