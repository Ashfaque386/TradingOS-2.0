'use client'

import { useEffect, useId, useRef, useState } from 'react'

/**
 * A button that opens a small panel beside it. Escape, a click elsewhere and `close` shut it, and focus
 * goes back to the button. The panel holds ordinary buttons and links, reached with Tab.
 */
export function Menu({
  label,
  title,
  buttonClassName = 'icon-btn',
  button,
  side = 'below',
  testId,
  children,
}: {
  /** The button's name for a screen reader. */
  label: string
  title?: string
  buttonClassName?: string
  button: React.ReactNode
  /** Where the panel opens: under the button, or above it (the phone's bar). */
  side?: 'below' | 'above'
  testId?: string
  children: (close: () => void) => React.ReactNode
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setOpen(false)
      trigger.current?.focus()
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div className="menu" ref={root}>
      <button
        ref={trigger}
        type="button"
        className={buttonClassName}
        aria-label={label}
        title={title}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        data-testid={testId}
        onClick={() => setOpen((now) => !now)}
      >
        {button}
      </button>
      {open && (
        <div id={panelId} className={`menu-panel menu-panel-${side}`} role="group" aria-label={label}>
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  )
}
