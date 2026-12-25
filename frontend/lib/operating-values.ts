// The values of the Settings pages in words: how each reads, what typing means, and whether the server
// would take it. The rules mirror src/core/operator_settings.py (the server decides; this lets the page
// say so before a round trip). A rate kept as a fraction (0.07) is shown and typed as a percentage (7).

import type { OperatingValue, OperatingValueValue } from '@/lib/api'
import type { SettingsPage } from '@/lib/settings-view'

type Choices = Pick<OperatingValue, 'choices' | 'choice_labels'>

/** What a choice is called: the server's word for it, else On or Off. */
export function choiceLabel(entry: Choices, choice: string): string {
  const named = entry.choice_labels[entry.choices.indexOf(choice)]
  return named ?? (choice === 'on' ? 'On' : choice === 'off' ? 'Off' : choice)
}

/** A value that is simply on or off: a switch, not a row of buttons. */
export function isOnOff(entry: Pick<OperatingValue, 'kind' | 'choices'>): boolean {
  return entry.kind === 'choice' && entry.choices.length === 2 && entry.choices.includes('on') && entry.choices.includes('off')
}

const isFraction = (entry: Pick<OperatingValue, 'unit'>) => entry.unit === 'fraction'

/** A number without float noise: 7.000000000000001 reads as 7. */
function plain(n: number): string {
  return String(Number(n.toPrecision(12)))
}

const grouped = (n: number) => n.toLocaleString('en-IN', { maximumFractionDigits: 2 })

/** The word beside a number: "trades", "trade" for one, "%" for a fraction; '' when it needs none. */
export function unitWord(entry: Pick<OperatingValue, 'unit'>, value?: OperatingValueValue): string {
  if (isFraction(entry)) return '%'
  const unit = entry.unit ?? ''
  if (unit === '₹') return ''
  return value === 1 && /^[a-z]+s$/.test(unit) ? unit.slice(0, -1) : unit
}

/** How a value reads in a sentence. */
export function formatValue(entry: Pick<OperatingValue, 'unit' | 'kind'> & Choices, value: OperatingValueValue): string {
  if (value === null) return 'Not set'
  if (typeof value === 'string') return choiceLabel(entry, value)
  if (entry.unit === '₹') return `₹${grouped(value)}`
  const word = unitWord(entry, value)
  const number = plain(isFraction(entry) ? value * 100 : value)
  return word === '' ? number : word.startsWith('%') || word === 'R' ? `${number}${word}` : `${number} ${word}`
}

/** The allowed range in words, in the units the value is typed in: "1 to 50", "₹1 or more". */
export function limitsText(entry: Pick<OperatingValue, 'unit' | 'minimum' | 'maximum'>): string {
  const scale = isFraction(entry) ? 100 : 1
  const say = (n: number) => (entry.unit === '₹' ? `₹${grouped(n)}` : plain(n * scale))
  if (entry.minimum === null) return entry.maximum === null ? '' : `Up to ${say(entry.maximum)}`
  // A ceiling nobody reaches (a million million rupees) is not worth a line.
  if (entry.maximum === null || entry.maximum >= 1e12) return `${say(entry.minimum)} or more`
  return `${say(entry.minimum)} to ${say(entry.maximum)}`
}

/** The text a number's box holds. */
export function inputText(entry: Pick<OperatingValue, 'unit'>, value: OperatingValueValue): string {
  if (value === null) return ''
  if (typeof value === 'string') return value
  if (entry.unit === '₹') return grouped(value)
  return isFraction(entry) ? plain(value * 100) : plain(value)
}

export type Parsed = { ok: true; value: OperatingValueValue } | { ok: false; message: string }

/** What the text typed for a number means as a value the server takes, or why it would refuse it. */
export function parseInput(entry: Pick<OperatingValue, 'kind' | 'unit' | 'minimum' | 'maximum' | 'nullable'>, text: string): Parsed {
  const trimmed = text.trim()
  if (trimmed === '') return entry.nullable ? { ok: true, value: null } : { ok: false, message: 'This needs a number.' }
  // Indian grouping (5,00,000), a rupee sign or a percent sign are all fine to type.
  const cleaned = trimmed.replace(/[₹,%\s]/g, '').replace(/^−/, '-')
  if (!/^-?\d+(\.\d+)?$/.test(cleaned)) return { ok: false, message: 'Type a number.' }
  const typed = Number(cleaned)
  if (entry.kind === 'integer' && !Number.isInteger(typed)) return { ok: false, message: 'Type a whole number.' }
  const value = isFraction(entry) ? Number((typed / 100).toPrecision(12)) : typed
  if ((entry.minimum !== null && value < entry.minimum) || (entry.maximum !== null && value > entry.maximum)) {
    return { ok: false, message: `It must be ${lowerFirst(limitsText(entry))}.` }
  }
  return { ok: true, value }
}

const lowerFirst = (text: string) => text.charAt(0).toLowerCase() + text.slice(1)

export type ValueSection = { heading: string; values: OperatingValue[] }

/** A page's values under their headings, in the server's order, and the rarely changed ones apart. */
export function valuesOn(values: OperatingValue[], page: SettingsPage): { sections: ValueSection[]; advanced: OperatingValue[] } {
  const sections: ValueSection[] = []
  const advanced: OperatingValue[] = []
  for (const entry of values) {
    if (entry.page !== page) continue
    if (entry.advanced) {
      advanced.push(entry)
      continue
    }
    const section = sections.find((s) => s.heading === entry.heading)
    if (section) section.values.push(entry)
    else sections.push({ heading: entry.heading, values: [entry] })
  }
  return { sections, advanced }
}

/** The values whose name, help, heading or choices hold every word typed. */
export function valuesMatching(values: OperatingValue[], text: string): OperatingValue[] {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean)
  if (words.length === 0) return []
  return values.filter((entry) => {
    const about = [entry.label, entry.help, entry.heading, ...entry.choice_labels].join(' ').toLowerCase()
    return words.every((word) => about.includes(word))
  })
}

/** Whether a risk limit's change and going live need someone other than the person who asked. Until the
 * values are read, the stricter answer. */
export function needsSecondPerson(values: Pick<OperatingValue, 'key' | 'value'>[] | null | undefined): boolean {
  return values?.find((entry) => entry.key === 'second_person')?.value !== 'off'
}

/** What to ask before a change that cannot be taken back quietly, or null when it just saves. */
export function askFirst(entry: OperatingValue, value: OperatingValueValue): { title: string; description: string; confirmLabel: string } | null {
  if (entry.key === 'live_starting_capital') {
    return {
      title: 'Change the live starting capital',
      description:
        value === null
          ? 'Live equity will no longer be measured, and the live kill switch will not judge drawdown until a value is set again.'
          : `Live equity will be measured from ${formatValue(entry, value)}. This is the baseline the live kill switch judges drawdown from: set it to what the live account really started with.`,
      confirmLabel: 'Save',
    }
  }
  if (entry.key === 'orchestrator_mode' && value === 'live') {
    return {
      title: 'Trade with real money',
      description: 'From the next session the desk sends its orders to your broker. The server refuses this until the go-live checks pass and the sign-off is approved.',
      confirmLabel: 'Trade live',
    }
  }
  if (entry.key === 'orchestrator_live_autonomy' && value === 'on') {
    return {
      title: 'Send live trades without asking',
      description: 'In live trading, orders then go to your broker with nobody asked first.',
      confirmLabel: 'Stop asking',
    }
  }
  if (entry.key === 'second_person' && value === 'off') {
    return {
      title: 'Stop asking a second person',
      description: 'One administrator or risk manager can then change any risk limit, the drawdown that trips the kill switch included, and approve going live, with nobody else checking. So can anyone who gets into such an account. Every step is still written to the audit log.',
      confirmLabel: 'Stop asking',
    }
  }
  if (entry.key === 'orchestrator' && value === 'off') {
    return {
      title: 'Turn the trading day off',
      description: 'While it is off, nothing watches the setups, and nothing closes an open trade at its stop, its target or 3:10 PM.',
      confirmLabel: 'Turn off',
    }
  }
  return null
}
