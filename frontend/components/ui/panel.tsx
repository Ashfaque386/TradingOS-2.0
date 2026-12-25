import { type ReactNode, useId } from 'react'
import { cn } from '@/lib/utils'

/** A titled part of a page. `note` is one line on what it shows; `actions` sit at its right. */
export function Panel({
  title,
  note,
  actions,
  children,
  className,
  level = 2,
}: {
  title: ReactNode
  note?: ReactNode
  actions?: ReactNode
  children?: ReactNode
  className?: string
  level?: 2 | 3
}) {
  const id = useId()
  const Heading = level === 2 ? 'h2' : 'h3'
  return (
    <section className={cn('panel', className)} aria-labelledby={id}>
      <header className="panel-head">
        <div>
          <Heading id={id}>{title}</Heading>
          {note && <p>{note}</p>}
        </div>
        {actions}
      </header>
      {children}
    </section>
  )
}

/** What a part says when it has nothing to show: why, and what fills it. */
export function Empty({ children, role }: { children: ReactNode; role?: 'status' }) {
  return <p className="empty" role={role}>{children}</p>
}

/** A long list that scrolls where it is, about six rows tall, instead of stretching the page. */
export function ScrollBox({ label, children, tall }: { label: string; children: ReactNode; tall?: boolean }) {
  return (
    <div className={cn('scroll-box', tall && 'scroll-box-tall')} role="region" aria-label={label} tabIndex={0}>
      {children}
    </div>
  )
}
