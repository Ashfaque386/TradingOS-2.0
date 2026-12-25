// How a risk limit reads and what typing one means (e2e/settings-logic.spec.ts). The server decides.

import type { RiskLimitCatalogEntry } from './api'
import { rupees } from './format'

/** `₹5,00,000`, `15%`, `5 positions`: a limit's value as a person says it. */
export function limitText(value: number, unit: string): string {
  if (unit === '₹') return rupees(value, Number.isInteger(value) ? 0 : 2)
  const number = value.toLocaleString('en-IN', { maximumFractionDigits: 4 })
  return unit === '%' ? `${number}%` : unit === '' ? number : `${number} ${unit}`
}

/** The number typed, with or without ₹, commas and %; null for anything else. */
export function typedNumber(text: string): number | null {
  const cleaned = text.replace(/[₹,%\s]/g, '')
  return /^\d+(\.\d+)?$/.test(cleaned) ? Number(cleaned) : null
}

/** Why the server would refuse this limit, or null. */
export function limitProblem(limit: Pick<RiskLimitCatalogEntry, 'minimum' | 'maximum' | 'unit'>, value: number | null): string | null {
  if (value === null) return 'Type a number.'
  if (value < limit.minimum || value > limit.maximum) return `It must be ${limitText(limit.minimum, limit.unit)} to ${limitText(limit.maximum, limit.unit)}.`
  return null
}
