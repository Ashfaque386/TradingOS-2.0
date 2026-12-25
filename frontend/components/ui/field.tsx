'use client'

import { useId } from 'react'

export function Field({
  label,
  hint,
  error,
  children,
}: {
  label: string
  hint?: string
  error?: string
  children: (id: string) => React.ReactNode
}) {
  const id = useId()
  return (
    <div className="ui-field">
      <label htmlFor={id}>{label}</label>
      {children(id)}
      {error ? <small className="ui-field-error" role="alert">{error}</small> : hint ? <small>{hint}</small> : null}
    </div>
  )
}
