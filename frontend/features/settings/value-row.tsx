'use client'

import { type FormEvent, useId, useState } from 'react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Segments } from '@/components/ui/segments'
import { Switch } from '@/components/ui/switch'
import { useSettingsValues } from '@/features/settings/settings-values'
import type { OperatingValue, OperatingValueValue } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { askFirst, choiceLabel, formatValue, inputText, isOnOff, limitsText, parseInput, unitWord } from '@/lib/operating-values'

const same = (a: OperatingValueValue, b: OperatingValueValue) => a === b

/**
 * One setting: what it is called, one line on what it does, and its control. A switch or a choice saves
 * at the click; a number when it is entered. The dot marks a value that is not the app's own; the
 * question mark opens what is allowed, who set it, and the way back.
 */
export function ValueRow({ entry, where }: { entry: OperatingValue; where?: string }) {
  const { canEdit, save, restore, saved } = useSettingsValues()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [asking, setAsking] = useState<{ value: OperatingValueValue; words: NonNullable<ReturnType<typeof askFirst>> } | null>(null)
  const helpId = useId()
  const moreId = useId()
  const changed = entry.overridden && !same(entry.value, entry.default)
  const locked = !canEdit || busy
  const allowed = entry.kind === 'choice' ? '' : limitsText(entry)

  async function run(work: () => Promise<void>, failure: string) {
    setBusy(true)
    setError(null)
    try {
      await work()
    } catch (err) {
      setError(messageOf(err, failure))
    } finally {
      setBusy(false)
    }
  }

  function choose(value: OperatingValueValue) {
    if (same(value, entry.value)) return
    const words = askFirst(entry, value)
    if (words) setAsking({ value, words })
    else void run(() => save(entry, value), 'That was not saved.')
  }

  return (
    <li className="set-row" data-testid={`opv-${entry.key}`}>
      <div className="set-row-text">
        <b>{entry.label}</b>
        {changed && <i className="set-dot" title="Changed from the app’s own value" />}
        <button type="button" className="set-ask" aria-expanded={open} aria-controls={open ? moreId : undefined} aria-label={`More about ${entry.label}`} onClick={() => setOpen((is) => !is)}>
          ?
        </button>
        <p id={helpId}>{entry.help}</p>
        {where && <small>{where}</small>}
        {open && (
          <div className="set-more" id={moreId}>
            {allowed && <span>Allowed: {allowed}{entry.nullable ? ', or empty' : ''}.</span>}{' '}
            {changed ? (
              <>
                <span>
                  Changed{entry.updated_by && ` by ${entry.updated_by}`}{entry.updated_at && ` on ${momentShort(entry.updated_at)}`}.
                </span>{' '}
                {canEdit && (
                  <button type="button" className="link-btn" disabled={busy} onClick={() => void run(() => restore(entry), 'That could not be put back.')}>
                    Go back to {formatValue(entry, entry.default)}
                  </button>
                )}
              </>
            ) : (
              <span>This is the app&rsquo;s own value{entry.default === null ? '' : `, ${formatValue(entry, entry.default)}`}.</span>
            )}
          </div>
        )}
        {error && <p className="set-row-error" role="alert">{error}</p>}
      </div>

      <div className="set-row-control">
        {saved?.key === entry.key && !busy && !error && (
          <span className="set-saved" role="status">
            Saved.{' '}
            <button type="button" className="link-btn" onClick={() => void run(saved.undo, 'That could not be undone.')}>Undo</button>
          </span>
        )}
        {isOnOff(entry) ? (
          <Switch checked={entry.value === 'on'} label={entry.label} describedBy={helpId} disabled={!canEdit} busy={busy} onChange={(on) => choose(on ? 'on' : 'off')} />
        ) : entry.kind === 'choice' ? (
          <Segments
            label={entry.label}
            value={String(entry.value)}
            options={entry.choices.map((id) => ({ id, label: choiceLabel(entry, id) }))}
            disabled={locked}
            onChange={choose}
          />
        ) : (
          // Keyed on the value, so the box follows a change made anywhere else, an undo included.
          <NumberBox key={String(entry.value)} entry={entry} describedBy={helpId} disabled={locked} onSave={choose} />
        )}
      </div>

      {asking && (
        <ConfirmDialog
          title={asking.words.title}
          description={asking.words.description}
          confirmLabel={asking.words.confirmLabel}
          busyLabel="Saving…"
          onConfirm={() => save(entry, asking.value)}
          onClose={() => setAsking(null)}
        />
      )}
    </li>
  )
}

/** A number and its unit. Nothing is saved until Enter or Save: a half-typed number must never be one the desk trades on. */
function NumberBox({ entry, describedBy, disabled, onSave }: { entry: OperatingValue; describedBy: string; disabled: boolean; onSave: (value: OperatingValueValue) => void }) {
  const [text, setText] = useState(() => inputText(entry, entry.value))
  const errorId = useId()
  const parsed = parseInput(entry, text)
  const touched = parsed.ok ? !same(parsed.value, entry.value) : true
  const back = () => setText(inputText(entry, entry.value))
  const unit = unitWord(entry, parsed.ok ? parsed.value : entry.value)

  function submit(event: FormEvent) {
    event.preventDefault()
    if (parsed.ok && touched) onSave(parsed.value)
  }

  return (
    <form className="set-number" onSubmit={submit}>
      <span className="set-number-box" data-money={entry.unit === '₹' || undefined}>
        {entry.unit === '₹' && <span aria-hidden="true">₹</span>}
        <input
          inputMode={entry.kind === 'integer' ? 'numeric' : 'decimal'}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Escape') back()
          }}
          aria-label={entry.label}
          aria-describedby={parsed.ok ? describedBy : errorId}
          aria-invalid={!parsed.ok}
          placeholder={entry.nullable ? 'Not set' : undefined}
          disabled={disabled}
          autoComplete="off"
        />
        {unit && <span className="set-unit">{unit}</span>}
      </span>
      {touched && (
        <>
          <button type="submit" className="btn btn-primary btn-small" disabled={disabled || !parsed.ok}>Save</button>
          <button type="button" className="btn btn-quiet btn-small" disabled={disabled} onClick={back}>Cancel</button>
        </>
      )}
      {!parsed.ok && <small id={errorId} className="set-number-problem">{parsed.message}</small>}
    </form>
  )
}
