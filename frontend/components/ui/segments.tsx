'use client'

import { cn } from '@/lib/utils'

/** One of a few, all in view: a period, a filter, a way of looking at the same thing. `calm` for one
 * inside a panel, where the filled colour would compete with what it filters. */
export function Segments<T extends string>({
  label,
  value,
  options,
  onChange,
  calm,
  disabled = false,
}: {
  label: string
  value: T
  options: readonly { id: T; label: string }[]
  onChange: (value: T) => void
  calm?: boolean
  disabled?: boolean
}) {
  return (
    <div className={cn('seg', calm && 'seg-calm')} role="group" aria-label={label}>
      {options.map((option) => (
        <button key={option.id} type="button" aria-pressed={value === option.id} disabled={disabled} onClick={() => onChange(option.id)}>
          {option.label}
        </button>
      ))}
    </div>
  )
}
