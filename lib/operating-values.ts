// Settings > Operating values in words: how each value reads, what an input means, and whether the
// server would take it. The rules mirror src/core/operator_settings.py (the server decides; this lets
// the form say so before a round trip). A rate kept as a fraction (0.07) is shown and typed as a
// percentage (7).

import type { OperatingValue, OperatingValueValue } from '@/lib/api'
import { STALE_PRICE_SECONDS } from '@/lib/paper-trading'

const CHOICE_LABELS: Record<string, string> = { cnc: 'Delivery (CNC)', mis: 'Intraday (MIS)', on: 'On', off: 'Off' }

export function choiceLabel(choice: string): string {
  return CHOICE_LABELS[choice] ?? choice
}

const isFraction = (entry: Pick<OperatingValue, 'unit'>) => entry.unit === 'fraction'

/** A number without float noise: 7.000000000000001 reads as 7. */
function plain(n: number): string {
  return String(Number(n.toPrecision(12)))
}

/** How a value reads in the list. */
export function formatValue(entry: Pick<OperatingValue, 'unit' | 'kind'>, value: OperatingValueValue): string {
  if (value === null) return 'Not set'
  if (typeof value === 'string') return choiceLabel(value)
  if (isFraction(entry)) return `${plain(value * 100)}%`
  if (entry.unit === '₹') return `₹${value.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
  if (entry.unit === '%') return `${plain(value)}%`
  if (value === 0 && entry.unit === 's') return '0 s (off)'
  return entry.unit ? `${plain(value)} ${entry.unit}` : plain(value)
}

/** The allowed range in words, in the units the input is typed in. */
export function limitsText(entry: Pick<OperatingValue, 'unit' | 'minimum' | 'maximum' | 'kind' | 'choices'>): string {
  if (entry.kind === 'choice') return entry.choices.map(choiceLabel).join(' or ')
  if (entry.minimum === null || entry.maximum === null) return ''
  const scale = isFraction(entry) ? 100 : 1
  const unit = isFraction(entry) ? '%' : entry.unit === '₹' ? '' : entry.unit ? ` ${entry.unit}` : ''
  const low = entry.unit === '₹' ? `₹${entry.minimum.toLocaleString('en-IN')}` : plain(entry.minimum * scale)
  const high = entry.unit === '₹' ? `₹${entry.maximum.toLocaleString('en-IN')}` : plain(entry.maximum * scale)
  return `${low} to ${high}${unit}`
}

/** The text an input starts with when a value is edited. */
export function inputText(entry: Pick<OperatingValue, 'unit'>, value: OperatingValueValue): string {
  if (value === null) return ''
  if (typeof value === 'string') return value
  return isFraction(entry) ? plain(value * 100) : plain(value)
}

export type Parsed = { ok: true; value: OperatingValueValue } | { ok: false; message: string }

/** What the typed text means as a value the server takes, or why it would refuse it. */
export function parseInput(
  entry: Pick<OperatingValue, 'label' | 'kind' | 'unit' | 'minimum' | 'maximum' | 'choices' | 'nullable'>,
  text: string,
): Parsed {
  const trimmed = text.trim()
  if (entry.kind === 'choice') {
    return entry.choices.includes(trimmed)
      ? { ok: true, value: trimmed }
      : { ok: false, message: `Choose ${entry.choices.map(choiceLabel).join(' or ')}.` }
  }
  if (trimmed === '') {
    return entry.nullable ? { ok: true, value: null } : { ok: false, message: `${entry.label} needs a value.` }
  }
  // Indian grouping (5,00,000), a rupee sign or a percent sign are all fine to type.
  const cleaned = trimmed.replace(/[₹,%\s]/g, '')
  if (!/^-?\d+(\.\d+)?$/.test(cleaned)) return { ok: false, message: 'Type a number.' }
  const typed = Number(cleaned)
  if (entry.kind === 'integer' && !Number.isInteger(typed)) return { ok: false, message: 'Type a whole number.' }
  const value = isFraction(entry) ? Number((typed / 100).toPrecision(12)) : typed
  if ((entry.minimum !== null && value < entry.minimum) || (entry.maximum !== null && value > entry.maximum)) {
    return { ok: false, message: `Must be ${limitsText(entry)}.` }
  }
  return { ok: true, value }
}

export type ValueGroup = { group: string; label: string; values: OperatingValue[] }

/** The values in their groups, in the order the server lists them. */
export function groupValues(values: OperatingValue[]): ValueGroup[] {
  const groups: ValueGroup[] = []
  for (const v of values) {
    let g = groups.find((x) => x.group === v.group)
    if (!g) {
      g = { group: v.group, label: v.group_label, values: [] }
      groups.push(g)
    }
    g.values.push(v)
  }
  return groups
}

/** The stale-price limit in force, or the shipped default until the values have loaded. */
export function staleAfterSeconds(values: OperatingValue[] | null): number {
  const entry = values?.find((v) => v.key === 'paper_stale_price_seconds')
  return typeof entry?.value === 'number' ? entry.value : STALE_PRICE_SECONDS
}
