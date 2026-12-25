'use client'

import Link from 'next/link'
import { useState } from 'react'
import { RotateCcw } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type OperatingValue, type OperatingValueValue, ApiError, getOperatingValues, restoreOperatingValue, setOperatingValue } from '@/lib/api'
import { indiaStamp } from '@/lib/time'
import { choiceLabel, formatValue, groupValues, inputText, limitsText, parseInput } from '@/lib/operating-values'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

// The values the engine, the Paper Desk, sign-in and the backups run on, set here rather than in a
// deploy file. A saved value applies at once and after every restart; "Restore default" puts back the
// one the app ships with.

function ValueRow({ entry, canEdit, onChanged }: { entry: OperatingValue; canEdit: boolean; onChanged: () => Promise<void> }) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<OperatingValueValue | undefined>(undefined)
  const parsed = editing ? parseInput(entry, text) : null

  function start() {
    setText(inputText(entry, entry.value))
    setError(null)
    setEditing(true)
  }

  async function save(value: OperatingValueValue) {
    setBusy(true)
    setError(null)
    try {
      await setOperatingValue(entry.key, value)
      setEditing(false)
      await onChanged()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The value was not saved.')
    } finally {
      setBusy(false)
    }
  }

  async function restore() {
    setBusy(true)
    setError(null)
    try {
      await restoreOperatingValue(entry.key)
      await onChanged()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The default was not restored.')
    } finally {
      setBusy(false)
    }
  }

  function submit() {
    if (!parsed?.ok) return
    // The live starting capital is the baseline the live kill switch judges drawdown from.
    if (entry.key === 'live_starting_capital') setConfirming(parsed.value)
    else void save(parsed.value)
  }

  return (
    <li className="opv-row" data-testid={`opv-${entry.key}`}>
      <div className="opv-text">
        <strong>{entry.label}</strong>
        <p>{entry.help}</p>
        {entry.overridden && entry.updated_by && (
          <small>
            Set by {entry.updated_by}
            {entry.updated_at && ` on ${indiaStamp(entry.updated_at)} IST`}. Default: {formatValue(entry, entry.default)}.
          </small>
        )}
      </div>

      <div className="opv-value">
        {!editing && (
          <>
            <span className={entry.overridden ? 'opv-current opv-set' : 'opv-current'}>{formatValue(entry, entry.value)}</span>
            {canEdit && (
              <span className="opv-actions">
                <button className="set-btn set-btn-secondary" disabled={busy} onClick={start} aria-label={`Change ${entry.label}`}>
                  Change
                </button>
                {entry.overridden && (
                  <button className="set-btn set-btn-ghost" disabled={busy} onClick={() => void restore()} title="Restore default" aria-label={`Restore the default for ${entry.label}`}>
                    <RotateCcw className="size-3.5" /> Default
                  </button>
                )}
              </span>
            )}
          </>
        )}

        {editing && (
          <form
            className="opv-edit"
            onSubmit={(e) => {
              e.preventDefault()
              submit()
            }}
          >
            {entry.kind === 'choice' ? (
              <select className="set-input" value={text} onChange={(e) => setText(e.target.value)} aria-label={entry.label} autoFocus>
                {entry.choices.map((c) => (
                  <option key={c} value={c}>{choiceLabel(c)}</option>
                ))}
              </select>
            ) : (
              <input
                className="set-input"
                inputMode="decimal"
                value={text}
                onChange={(e) => setText(e.target.value)}
                aria-label={entry.label}
                aria-invalid={parsed?.ok === false}
                placeholder={entry.nullable ? 'Not set' : undefined}
                autoFocus
              />
            )}
            <button className="set-btn set-btn-primary" type="submit" disabled={busy || !parsed?.ok}>
              {busy ? 'Saving…' : 'Save'}
            </button>
            <button className="set-btn set-btn-ghost" type="button" disabled={busy} onClick={() => setEditing(false)}>
              Cancel
            </button>
            <small className={parsed?.ok === false && text.trim() !== '' ? 'opv-hint opv-hint-bad' : 'opv-hint'}>
              {parsed?.ok === false && text.trim() !== '' ? parsed.message : `${limitsText(entry)}${entry.nullable ? '; leave empty for not set' : ''}`}
            </small>
          </form>
        )}
        {error && <p className="opv-hint opv-hint-bad" role="alert">{error}</p>}
      </div>

      {confirming !== undefined && (
        <ConfirmDialog
          title="Change the live starting capital"
          description={
            confirming === null
              ? 'Live equity will no longer be measured, and the live kill switch will not judge drawdown until a value is set again.'
              : `Live equity will be measured from ${formatValue(entry, confirming)}. This is the baseline the live kill switch judges drawdown from: set it to what the live account really started with.`
          }
          confirmLabel="Save"
          busyLabel="Saving…"
          onConfirm={async () => {
            await save(confirming)
          }}
          onClose={() => setConfirming(undefined)}
        />
      )}
    </li>
  )
}

export function OperatingValuesSection() {
  const { role } = useAuth()
  const canEdit = can(role, 'PUT /api/v1/settings/operating-values/{key}')
  const { data, error, loading, refresh } = usePolling(getOperatingValues, { intervalMs: 300_000 })

  return (
    <div className="set-block" aria-label="Operating values" data-testid="operating-values-section">
      <div className="set-block-head">
        <div>
          <h2>Operating values</h2>
          <p>
            What the engine, the Paper Desk, sign-in and the backups run on. A change applies at once and is kept across restarts;
            each one is in the audit log.
          </p>
        </div>
      </div>

      {!canEdit && <p className="set-inbound-note mb-3">Read-only — SystemAdministrator role required to change these.</p>}
      {error && <ErrorNotice message={`Could not read the operating values: ${error}`} onRetry={() => void refresh()} className="mb-3" />}
      {loading && !data && !error && <p className="set-inbound-note">Reading the values…</p>}

      {data &&
        groupValues(data.values).map((group) => (
          <section key={group.group} className="opv-group" aria-label={group.label}>
            <h3>{group.label}</h3>
            <ul>
              {group.values.map((entry) => (
                <ValueRow key={entry.key} entry={entry} canEdit={canEdit} onChanged={refresh} />
              ))}
            </ul>
          </section>
        ))}
      {data && <p className="set-inbound-note">&ldquo;Trade on&rdquo; can be set to live only once the desk&apos;s own record allows it and a second person agrees. <Link href="/system/go-live">See where that stands</Link></p>}
    </div>
  )
}
