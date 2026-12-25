import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'

export type Tone = '' | 'up' | 'down' | 'warn'

/** The figures a page opens with: the one that matters large, the rest beside it. */
export function Stats({ label, children }: { label: string; children: ReactNode }) {
  return <dl className="stats" aria-label={label}>{children}</dl>
}

export function Stat({ label, tone = '', lead, children }: { label: ReactNode; tone?: Tone; lead?: boolean; children: ReactNode }) {
  return (
    <div className={cn(lead && 'stat-lead')}>
      <dt>{label}</dt>
      <dd className={tone}>{children}</dd>
    </div>
  )
}

/** Names on the left, their values on the right. */
export function Pairs({ label, children }: { label?: string; children: ReactNode }) {
  return <dl className="pairs" aria-label={label}>{children}</dl>
}

export function Pair({ name, tone = '', children }: { name: ReactNode; tone?: Tone; children: ReactNode }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd className={tone}>{children}</dd>
    </div>
  )
}

/** How a share compares with the largest one beside it. The words next to it say the figure. */
export function Meter({ share, tone = '' }: { share: number; tone?: Tone }) {
  return (
    <div className="meter" aria-hidden="true">
      <i className={tone} style={{ width: `${Math.max(0, Math.min(1, share)) * 100}%` }} />
    </div>
  )
}

/** A bar either side of the middle: how far up or down, against the furthest beside it. */
export function Swing({ value, widest }: { value: number | null; widest: number }) {
  const share = value === null ? 0 : Math.min(1, Math.abs(value) / widest) * 50
  return (
    <span className="swing">
      {value !== null && value !== 0 && <i className={value > 0 ? 'up' : 'down'} style={value > 0 ? { left: '50%', width: `${share}%` } : { right: '50%', width: `${share}%` }} />}
    </span>
  )
}
