'use client'

import { type FormEvent, type ReactNode, useId, useState } from 'react'
import { Check, CircleAlert, TriangleAlert } from 'lucide-react'
import { Modal } from '@/components/ui/modal'
import { Panel } from '@/components/ui/panel'
import { messageOf } from '@/lib/errors'

/** The top of a page that keeps itself up to date: whether it is, in a word and a line, and the button
 * that does it now. */
export function StatusPanel({ tone, title, children, action, testId }: { tone: 'ok' | 'warn' | 'bad'; title: string; children: ReactNode; action?: ReactNode; testId?: string }) {
  const id = useId()
  const Icon = tone === 'ok' ? Check : tone === 'warn' ? TriangleAlert : CircleAlert
  return (
    <section className="panel set-status" aria-labelledby={id} data-tone={tone} data-testid={testId}>
      <span className="set-status-ball" aria-hidden="true"><Icon /></span>
      <div>
        <h2 id={id}>{title}</h2>
        {children}
      </div>
      {action}
    </section>
  )
}

/** A part most people never need: its name and one line, and a button that opens it. */
export function FoldedPanel({ title, note, children, startOpen = false }: { title: string; note: string; children: ReactNode; startOpen?: boolean }) {
  const [open, setOpen] = useState(startOpen)
  return (
    <Panel
      title={title}
      note={note}
      className={open ? undefined : 'panel-shut'}
      actions={<button type="button" className="btn" aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'}: ${title}`} onClick={() => setOpen((is) => !is)}>{open ? 'Hide' : 'Show'}</button>}
    >
      {open && children}
    </Panel>
  )
}

/** A labelled box, for one short thing to type. A secret is written and never read back. */
export function TextBox({ label, value, onChange, hint, secret, type = 'text', placeholder, disabled }: { label: string; value: string; onChange: (value: string) => void; hint?: ReactNode; secret?: boolean; type?: 'text' | 'email' | 'date' | 'time'; placeholder?: string; disabled?: boolean }) {
  const id = useId()
  return (
    <div className="set-box">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        className="ui-input"
        type={secret ? 'password' : type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        disabled={disabled}
        autoComplete={secret ? 'new-password' : 'off'}
        spellCheck={false}
      />
      {hint && <small>{hint}</small>}
    </div>
  )
}

export type Outcome = { ok: boolean; text: string }

/** Work a button starts: busy while it runs, then what came of it, in words. */
export function useWork() {
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  /** `work` says what came of it, or nothing; `words` puts a failure into them (the server's own, else `failure`). */
  async function run(work: () => Promise<string | Outcome | void>, failure: string, words: (err: unknown, failure: string) => string = messageOf): Promise<boolean> {
    setBusy(true)
    setOutcome(null)
    try {
      const said = await work()
      setOutcome(typeof said === 'string' ? { ok: true, text: said } : (said ?? null))
      return true
    } catch (err) {
      setOutcome({ ok: false, text: words(err, failure) })
      return false
    } finally {
      setBusy(false)
    }
  }
  return { busy, outcome, run }
}

/** A dialog with a few boxes in it. `problem` says why it cannot be sent yet; a refusal shows inside it,
 * and it closes only once `onSubmit` has gone through. */
export function FormDialog({ title, description, problem, confirmLabel, busyLabel, failure, onSubmit, onClose, children }: { title: string; description?: string; problem: string | null; confirmLabel: string; busyLabel: string; failure: string; onSubmit: () => Promise<void>; onClose: () => void; children: (busy: boolean) => ReactNode }) {
  const { busy, outcome, run } = useWork()
  const [tried, setTried] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setTried(true)
    if (!problem && (await run(onSubmit, failure))) onClose()
  }

  return (
    <Modal title={title} description={description} onClose={onClose} busy={busy}>
      <form className="ui-form" onSubmit={(event) => void submit(event)} noValidate>
        {children(busy)}
        {tried && problem && <p className="set-row-error" role="alert">{problem}</p>}
        <OutcomeLine outcome={outcome} />
        <div className="ui-modal-foot">
          <button type="button" className="btn btn-quiet" onClick={onClose} disabled={busy}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? busyLabel : confirmLabel}</button>
        </div>
      </form>
    </Modal>
  )
}

export function OutcomeLine({ outcome, testId }: { outcome: Outcome | null; testId?: string }) {
  if (!outcome) return null
  return outcome.ok ? <p className="saved" role="status" data-testid={testId} data-tone="ok">{outcome.text}</p> : <p className="notice-error" role="alert" data-testid={testId} data-tone="warn">{outcome.text}</p>
}
