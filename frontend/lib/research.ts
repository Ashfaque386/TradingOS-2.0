import type { ResearchScore, ResearchStudy } from './api'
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
}

export const settingName = (key: string): string => SETTING_WORDS[key] ?? key

/** A setting's value as a person reads it: an unset cost guard is off. */
export function settingValue(value: unknown): string {
  return value === null || value === undefined ? 'off' : String(value).replace(/^-/, MINUS)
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
