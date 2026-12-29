import type { ResearchIdea, ResearchRange, ResearchScore, ResearchStudy } from './api'
import { MINUS, plainly } from './format'

// The off-day research in words: its settings, its variants best first, and where a trade's result goes.

export const SETTING_WORDS: Record<string, string> = {
  orchestrator_target_r: 'Target, in R',
  orchestrator_stop_buffer_atr: 'Stop buffer, in ATR',
  orchestrator_min_edge: 'Minimum edge, in points',
  orchestrator_min_expected_r: 'Least expected R after costs',
  orchestrator_max_cost_r: 'Most costs, in R',
  orchestrator_min_stop_pct: 'Least stop distance, in %',
  orchestrator_skip_playbook: 'Playbook left out',
  orchestrator_max_position_pct: 'Largest position, in % of the capital',
  orchestrator_allow_short: 'Short selling',
  orchestrator_instrument: 'What setups are traded with',
  orchestrator_index_instrument: 'What index setups are traded with',
}

const CHOICE_WORDS: Record<string, string> = {
  cash: 'shares',
  skip: 'left out',
  fits: 'whatever fits',
  orb: 'opening-range breakout',
  ob_retest: 'order-block retest',
  sweep_reversal: 'liquidity-sweep reversal',
}

export const settingName = (key: string): string => SETTING_WORDS[key] ?? key

/** A setting's value as a person reads it: an unset cost guard is off. */
export function settingValue(value: unknown): string {
  if (value === null || value === undefined) return 'off'
  return CHOICE_WORDS[String(value)] ?? String(value).replace(/^-(?=\d)/, MINUS)
}

/** `Current settings`, `Minimum edge −5`, `Without order-block retest`. */
export function variantWords(name: string): string {
  if (name === 'current') return 'Current settings'
  return name[0].toUpperCase() + name.slice(1).replace(/ -(?=\d)/g, ` ${MINUS}`)
}

/** Fewer trades than this say little, whichever way they went: the study itself asks for as many. */
export const FEW_TRADES = 20

export interface VariantRow { name: string; score: ResearchScore; current: boolean; few: boolean }

/** Every variant, best average result first; one that never traded has none and goes last. */
export function rankedVariants(overall: Record<string, ResearchScore>): VariantRow[] {
  return Object.entries(overall)
    .map(([name, score]) => ({ name, score, current: name === 'current', few: score.trades < FEW_TRADES }))
    .sort((a, b) => (b.score.avg_r ?? -Infinity) - (a.score.avg_r ?? -Infinity) || Number(b.current) - Number(a.current))
}

/** What a study came to, in a few words. */
export function studyHeadline(study: Pick<ResearchStudy, 'proposals'>): string {
  const n = study.proposals.length
  return n === 0 ? 'No change is proposed' : n === 1 ? 'One change is proposed' : `${n} changes are proposed`
}

/** The study's own words, without the ones its headline has just said. */
export function studyReason(verdict: string): string {
  const rest = plainly(verdict).replace(/^No change is proposed: /, '')
  return rest.charAt(0).toUpperCase() + rest.slice(1)
}

/** What the costs do to the average trade, in a sentence. */
export function costWords(score: Pick<ResearchScore, 'gross_r' | 'cost_r' | 'avg_r'>): string | null {
  const { gross_r: gross, cost_r: cost, avg_r: net } = score
  if (gross === undefined || gross === null || cost === undefined || cost === null || net === null) return null
  if (gross <= 0) return 'The trades lose before costs, so cheaper trades would not be enough.'
  if (net <= 0) return 'The trades make a little before costs, and the costs take more than that.'
  return 'The trades make more than their costs.'
}

/** How far a running study is. */
export function progressWords(study: Pick<ResearchStudy, 'params'>): string {
  const at = study.params.progress
  if (!at) return 'It is finding the setups of the first day.'
  const day = `day ${at.played} of ${at.of}`
  return at.what === 'ideas' ? `The AI’s own ideas are being played now: ${day} is done.` : `The settings are being played one step either way: ${day} is done. The AI’s own ideas come after that.`
}

/** What became of an idea, in a word: not tried and why, or better or worse than the settings on days the
 * agent was not shown. Few trades say little, whichever way they went. */
export function ideaOutcome(idea: ResearchIdea): { word: string; tone: '' | 'up' | 'down' } {
  if (idea.refused) return { word: `Not tried: ${idea.refused}`, tone: '' }
  const its = idea.unseen?.avg_r, now = idea.current_unseen?.avg_r
  if (its === null || its === undefined) return { word: 'No trades', tone: '' }
  if ((idea.unseen?.trades ?? 0) < FEW_TRADES) return { word: 'Too few trades to say', tone: '' }
  if (now === null || now === undefined) return { word: 'Nothing to compare it with', tone: '' }
  const better = Math.round((its - now) * 100) / 100
  return better > 0 ? { word: 'Better than your settings', tone: 'up' } : better < 0 ? { word: 'Worse than your settings', tone: 'down' } : { word: 'The same as your settings', tone: '' }
}

export type RangeDraft = { on: boolean; low: string; high: string }

export const draftOf = (range: ResearchRange): RangeDraft => ({ on: range.on, low: range.low === null ? '' : String(range.low), high: range.high === null ? '' : String(range.high) })

/** A typed bound, which may be under zero, or null when it is not a plain number. */
export function boundOf(text: string): number | null {
  const cleaned = text.trim().replace(MINUS, '-')
  return /^-?\d+(\.\d+)?$/.test(cleaned) ? Number(cleaned) : null
}

/** Why the server would refuse this range, or null. A setting that is left alone keeps its last range. */
export function rangeProblem(range: ResearchRange, draft: RangeDraft): string | null {
  if (range.choices.length > 0) return null
  const low = boundOf(draft.low), high = boundOf(draft.high)
  if (low === null || high === null) return 'Type a number in both boxes.'
  if (low >= high) return 'The lowest must be under the highest.'
  if (range.minimum !== null && range.maximum !== null && (low < range.minimum || high > range.maximum)) return `It must stay within ${settingValue(range.minimum)} to ${settingValue(range.maximum)}.`
  return null
}

/** What may be tried, for someone who only reads it: `1 to 4`, `Shares, futures or options`. */
export function rangeWords(range: ResearchRange): string {
  if (!range.on) return 'Not tried'
  if (range.choices.length > 0) return 'Every choice'
  const unit = range.unit === '%' ? '%' : range.unit ? ` ${range.unit}` : ''
  return `${settingValue(range.low)} to ${settingValue(range.high)}${unit}`
}
