'use client'

/** On or off, applied at once. `label` names it where the words beside it are not its own label. */
export function Switch({
  checked,
  onChange,
  label,
  disabled = false,
  busy = false,
  id,
  describedBy,
}: {
  checked: boolean
  onChange: (checked: boolean) => void
  label: string
  disabled?: boolean
  busy?: boolean
  id?: string
  describedBy?: string
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      className="switch"
      aria-checked={checked}
      aria-label={label}
      aria-describedby={describedBy}
      aria-busy={busy || undefined}
      disabled={disabled || busy}
      onClick={() => onChange(!checked)}
    />
  )
}
