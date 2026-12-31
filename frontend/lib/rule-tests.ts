import type { RuleTest, RuleTests } from './api'
import { MINUS, dayShort, many } from './format'

// The tests of new trading rules on years of prices, in words.

const upper = (words: string): string => words.charAt(0).toUpperCase() + words.slice(1)

/** The finished tests: what passed first, then the best average result. */
export function rankedRules(tests: RuleTest[]): RuleTest[] {
  const best = (t: RuleTest) => t.results.shown?.avg_r ?? -Infinity
  return tests
    .filter((t) => t.status !== 'waiting')
    .sort((a, b) => Number(b.passed ?? false) - Number(a.passed ?? false) || best(b) - best(a))
}

export function ruleHeadline(tests: RuleTest[]): string {
  const done = tests.filter((t) => t.status === 'done')
  const passed = done.filter((t) => t.passed).length
  if (done.length === 0) return 'New rules'
  if (passed === 0) return `New rules: none of ${done.length} passes`
  return `New rules: ${passed} of ${done.length} ${passed === 1 ? 'passes' : 'pass'}`
}

/** `Stop's distance, in average daily ranges: 2; days it is held at most: 10`. */
export function ruleSettings(test: Pick<RuleTest, 'settings'>): string {
  const said = Object.entries(test.settings).map(([words, value]) => {
    const plain = words.split('; none:')[0]
    return `${plain}: ${value === null ? 'none' : String(value).replace(/^-(?=\d)/, MINUS)}`
  })
  return `${upper(said.join('; '))}.`
}

export function ruleOutcome(test: RuleTest): string {
  if (test.status === 'failed') return `Could not be tested: ${test.error}`
  const why = test.results.why ?? ''
  return test.passed ? `Passed: ${why}.` : `Failed: ${why}.`
}

/** How far the prices have come, and what is going on now. */
export function historyWords({ history: h, testing, note }: Pick<RuleTests, 'history' | 'testing' | 'note'>): string {
  if (h.years === 0) return 'No past prices are fetched: that is switched off in Settings > Trading desk.'
  if (testing) return `Testing ${many(testing.tests, 'rule')} now: ${testing.done} of ${many(testing.of, 'name')} played.`
  if (h.complete >= h.wanted && h.wanted > 0) return `Prices of ${many(h.wanted, 'name')} are here, up to ${dayShort(h.through)}.${note ? ` The tests wait: ${note}.` : ''}`
  const how = h.running ? 'Fetching prices from the broker now' : `Prices are fetched from the broker in the evening, after the study`
  return `${how}: ${h.complete} of ${many(h.wanted, 'name')} so far.${!h.running && h.note ? ` Last time: ${h.note}.` : ''}`
}
