'use client'

import Link from 'next/link'
import { useId, useState } from 'react'
import { ChevronLeft, ChevronRight, Plus } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import {
  ApiError,
  type JournalEntry,
  addJournalEntry,
  listJournalEntries,
  removeJournalEntry,
  replaceJournalEntry,
} from '@/lib/api'
import { tone } from '@/lib/format'
import { can } from '@/lib/permissions'
import { formatPrice } from '@/lib/screener-board'
import {
  INSTRUMENT_LABELS,
  type JournalForm,
  type JournalFormField,
  chargesText,
  checkForm,
  contextText,
  emptyForm,
  formFromEntry,
  formatPnl,
  istInputValue,
  monthBounds,
  monthLabel,
  monthOf,
  pnlCalendar,
  pnlTone,
  shiftMonth,
} from '@/lib/screener-journal'
import { useQuery } from '@/lib/use-query'

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

/** The trades a person writes down themselves, apart from the desk's own. */
export function MyTradesView() {
  const { user } = useAuth()
  const canWrite = can(user?.role, 'POST /api/v1/screener/journal')
  const [month, setMonth] = useState(() => monthOf(new Date()))
  const [editing, setEditing] = useState<JournalEntry | null>(null)
  const [writing, setWriting] = useState(false)

  const entries = useQuery('screener:journal', () => listJournalEntries({ limit: 200 }))
  const bounds = monthBounds(month)
  const closed = useQuery(`screener:journal:${month}`, () =>
    listJournalEntries({ exited_from: bounds.from, exited_to: bounds.to, limit: 1000 }),
  )

  const changed = () => {
    void entries.refresh()
    void closed.refresh()
  }

  return (
    <>
      {canWrite ? (
        editing || writing ? (
          <EntryForm
            key={editing?.id ?? 'new'}
            editing={editing}
            onDone={() => {
              setEditing(null)
              changed()
            }}
            onCancel={() => {
              setEditing(null)
              setWriting(false)
            }}
          />
        ) : (
          <button type="button" className="btn btn-primary write-down" onClick={() => setWriting(true)}>
            <Plus className="size-4" aria-hidden="true" />Write down a trade
          </button>
        )
      ) : (
        <p className="note" role="note">
          Your role reads the journal; adding, changing and removing trades is for a System Administrator, Portfolio
          Manager or Risk Manager.
        </p>
      )}
      <PnlCalendarCard
        month={month}
        onMonth={setMonth}
        entries={closed.data?.items ?? null}
        error={closed.error}
        onRetry={() => void closed.refresh()}
        capped={closed.data ? closed.data.total > closed.data.items.length : false}
      />
      <EntriesCard
        entries={entries.data?.items ?? null}
        total={entries.data?.total ?? 0}
        error={entries.error}
        onRetry={() => void entries.refresh()}
        canWrite={canWrite}
        onEdit={(entry) => {
          setEditing(entry)
          window.scrollTo({ top: 0, behavior: 'smooth' })
        }}
        onRemoved={(id) => {
          if (editing?.id === id) setEditing(null)
          changed()
        }}
      />
    </>
  )
}

function Field({
  label,
  name,
  error,
  hint,
  children,
}: {
  label: string
  name: JournalFormField
  error?: string
  hint?: string
  children: (props: { id: string; 'aria-invalid': boolean; 'aria-describedby'?: string }) => React.ReactNode
}) {
  const id = useId()
  const messageId = `${id}-${name}-message`
  return (
    <label className="entry-field" htmlFor={id}>
      <span>{label}</span>
      {children({ id, 'aria-invalid': Boolean(error), 'aria-describedby': error || hint ? messageId : undefined })}
      {error ? (
        <small id={messageId} className="down">
          {error}
        </small>
      ) : hint ? (
        <small id={messageId}>
          {hint}
        </small>
      ) : null}
    </label>
  )
}

function EntryForm({ editing, onDone, onCancel }: { editing: JournalEntry | null; onDone: () => void; onCancel: () => void }) {
  const headingId = useId()
  const [form, setForm] = useState<JournalForm>(() => (editing ? formFromEntry(editing) : emptyForm(new Date())))
  const [errors, setErrors] = useState<Partial<Record<JournalFormField, string>>>({})
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)

  const set = (field: JournalFormField) => (event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) =>
    setForm((current) => ({ ...current, [field]: event.target.value }))

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setFailure(null)
    setSaved(null)
    const checked = checkForm(form, new Date())
    if (!checked.ok) {
      setErrors(checked.errors)
      return
    }
    setErrors({})
    setBusy(true)
    try {
      const entry = editing
        ? await replaceJournalEntry(editing.id, checked.request)
        : await addJournalEntry(checked.request)
      if (!editing) {
        setForm(emptyForm(new Date()))
        setSaved(`Saved: ${entry.side} ${entry.quantity} ${entry.symbol}. ${contextText(entry.screener_context, entry.screener_context_note)}.`)
      }
      onDone()
    } catch (err) {
      setFailure(err instanceof ApiError ? err.message : 'The entry could not be saved.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel
      title={editing ? `Edit the trade in ${editing.symbol}` : 'Write down a trade'}
      note="Times are India time. Where the stock stood on the Screener’s board at the entry is kept with it."
      actions={<button type="button" className="btn btn-small" onClick={onCancel} disabled={busy}>{editing ? 'Cancel' : 'Close'}</button>}
    >
      <form className="entry-form" onSubmit={submit} noValidate aria-describedby={failure ? `${headingId}-failure` : undefined}>
        <Field label="Symbol" name="symbol" error={errors.symbol}>
          {(p) => <input {...p} value={form.symbol} onChange={set('symbol')} autoComplete="off" spellCheck={false} placeholder="e.g. RELIANCE" />}
        </Field>
        <Field label="Side" name="side">
          {(p) => (
            <select {...p} value={form.side} onChange={set('side')}>
              <option value="long">Long (bought first)</option>
              <option value="short">Short (sold first)</option>
            </select>
          )}
        </Field>
        <Field label="Instrument" name="instrument" hint="What the charges are estimated for.">
          {(p) => (
            <select {...p} value={form.instrument} onChange={set('instrument')}>
              {Object.entries(INSTRUMENT_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Quantity" name="quantity" error={errors.quantity}>
          {(p) => <input {...p} value={form.quantity} onChange={set('quantity')} inputMode="numeric" />}
        </Field>
        <Field label="Entry time (IST)" name="enteredAt" error={errors.enteredAt}>
          {(p) => <input {...p} type="datetime-local" value={form.enteredAt} onChange={set('enteredAt')} max={istInputValue(new Date())} />}
        </Field>
        <Field label={form.instrument === 'options' ? 'Entry premium (₹)' : 'Entry price (₹)'} name="entryPrice" error={errors.entryPrice}>
          {(p) => <input {...p} value={form.entryPrice} onChange={set('entryPrice')} inputMode="decimal" />}
        </Field>
        <Field label="Exit time (IST)" name="exitedAt" error={errors.exitedAt} hint="Empty while the trade is open.">
          {(p) => <input {...p} type="datetime-local" value={form.exitedAt} onChange={set('exitedAt')} />}
        </Field>
        <Field label={form.instrument === 'options' ? 'Exit premium (₹)' : 'Exit price (₹)'} name="exitPrice" error={errors.exitPrice}>
          {(p) => <input {...p} value={form.exitPrice} onChange={set('exitPrice')} inputMode="decimal" />}
        </Field>
        <Field
          label="Actual charges (₹)"
          name="actualCharges"
          error={errors.actualCharges}
          hint="From the contract note, both legs; replaces the estimate. Empty to use the estimate."
        >
          {(p) => <input {...p} value={form.actualCharges} onChange={set('actualCharges')} inputMode="decimal" />}
        </Field>
        <Field label="Tags" name="tags" error={errors.tags} hint="Separated by commas, e.g. breakout, demand block.">
          {(p) => <input {...p} value={form.tags} onChange={set('tags')} autoComplete="off" />}
        </Field>
        <Field label="Notes" name="notes" error={errors.notes}>
          {(p) => <textarea {...p} value={form.notes} onChange={set('notes')} rows={3} />}
        </Field>
        <div className="entry-foot">
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? 'Saving…' : editing ? 'Save changes' : 'Add to journal'}
          </button>
          <p className="note">
            The gross P&amp;L is the price difference times the quantity. Charges (brokerage, STT, exchange and SEBI fees,
            stamp duty, GST) are estimated once the trade is closed, unless you enter the actual ones; the net is the gross
            less those charges.
          </p>
        </div>
      </form>
      {failure && <p id={`${headingId}-failure`} role="alert" className="note down">{failure}</p>}
      {saved && <p role="status" className="note up">{saved}</p>}
    </Panel>
  )
}

function PnlCalendarCard({
  month,
  onMonth,
  entries,
  error,
  onRetry,
  capped,
}: {
  month: string
  onMonth: (month: string) => void
  entries: JournalEntry[] | null
  error: string | null
  onRetry: () => void
  capped: boolean
}) {
  const label = monthLabel(month)
  const calendar = entries ? pnlCalendar(entries, month) : null
  // Saturday and Sunday are shown only for a month that traded on one: a special session.
  const days = calendar?.weeks.some((week) => week.slice(5).some((cell) => cell && cell.trades > 0)) ? 7 : 5
  const weeks = (calendar?.weeks ?? []).map((week) => week.slice(0, days)).filter((week) => week.some(Boolean))

  return (
    <Panel
      title="P&L calendar"
      note="Closed trades by the day they closed: gross, and net after charges where every trade of the day has them."
      actions={
        <div className="month-steps" role="group" aria-label="Month">
          <button type="button" className="icon-btn" aria-label={`Previous month: ${monthLabel(shiftMonth(month, -1))}`} onClick={() => onMonth(shiftMonth(month, -1))}><ChevronLeft aria-hidden="true" /></button>
          <strong aria-live="polite">{label}</strong>
          <button type="button" className="icon-btn" aria-label={`Next month: ${monthLabel(shiftMonth(month, 1))}`} onClick={() => onMonth(shiftMonth(month, 1))}><ChevronRight aria-hidden="true" /></button>
        </div>
      }
    >
      {error && <ErrorNotice message={`The month could not be loaded: ${error}`} onRetry={onRetry} />}
      {!calendar ? (
        !error && <Empty role="status">Loading {label}…</Empty>
      ) : (
        <>
          <p className="month-sum" role="status" aria-label={`${label} summary`}>
            {calendar.trades === 0
              ? `No trade closed in ${label}.`
              : `${calendar.trades} closed ${calendar.trades === 1 ? 'trade' : 'trades'}: ${calendar.winners} gaining, ${calendar.losers} losing (by gross). Gross ${formatPnl(calendar.total)}; ${
                  calendar.net !== null
                    ? `net ${formatPnl(calendar.net)} after charges.`
                    : `no net: ${calendar.unpriced} ${calendar.unpriced === 1 ? 'trade has' : 'trades have'} no charges to take off (enter the actual charges).`
                }`}
            {capped && ' Only the first 1,000 closed trades of the month are counted.'}
          </p>
          <div className="table-wrap" role="region" aria-label={`${label}, scrolls sideways`} tabIndex={0}>
            <table className="month-table" data-empty={calendar.trades === 0 || undefined}>
              <caption className="sr-only">{label}: gross and net P&amp;L of the trades closed each day</caption>
              <thead>
                <tr>
                  {WEEKDAYS.slice(0, days).map((day) => (
                    <th key={day} scope="col">
                      {day}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {weeks.map((week, i) => (
                  <tr key={i}>
                    {week.map((cell, j) =>
                      cell ? (
                        <td key={cell.day} data-made={cell.pnl === null ? undefined : pnlTone(cell.pnl)}>
                          <span>{cell.date}</span>
                          {cell.pnl !== null && (
                            <>
                              <b>{formatPnl(cell.pnl)}</b>
                              <small>{cell.net !== null ? `net ${formatPnl(cell.net)}` : 'net: no charges'}</small>
                              <small>
                                {cell.trades} {cell.trades === 1 ? 'trade' : 'trades'}
                              </small>
                            </>
                          )}
                        </td>
                      ) : (
                        <td key={`pad-${j}`} aria-hidden="true" data-pad />
                      ),
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </Panel>
  )
}

const ENTERED = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Kolkata',
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

function istWhen(iso: string | null): string {
  return iso ? ENTERED.format(new Date(iso)) : '—'
}

function EntriesCard({
  entries,
  total,
  error,
  onRetry,
  canWrite,
  onEdit,
  onRemoved,
}: {
  entries: JournalEntry[] | null
  total: number
  error: string | null
  onRetry: () => void
  canWrite: boolean
  onEdit: (entry: JournalEntry) => void
  onRemoved: (id: string) => void
}) {
  return (
    <Panel
      title="Entries"
      note={`Newest first${entries && total > entries.length ? `: the latest ${entries.length} of ${total}` : ''}. “Board at entry” is where the stock stood on the Screener’s board then.`}
    >
      {error && <ErrorNotice message={`The journal could not be loaded: ${error}`} onRetry={onRetry} />}
      {!entries ? (
        !error && <Empty role="status">Loading the journal…</Empty>
      ) : entries.length === 0 ? (
        <Empty>No trade written down yet.</Empty>
      ) : (
        <ScrollBox label="Journal entries" tall>
          <table className="data-table entries">
            <caption className="sr-only">
              Journal entries: entry time, stock, side and instrument, quantity, prices, gross P&amp;L, charges, net P&amp;L,
              board at entry, tags
            </caption>
            <thead>
              <tr>
                <th scope="col">Entered</th>
                <th scope="col">Stock</th>
                <th scope="col">Side</th>
                <th scope="col" className="num">Qty</th>
                <th scope="col" className="num">Entry</th>
                <th scope="col" className="num">Exit</th>
                <th scope="col" className="num">P&amp;L (gross)</th>
                <th scope="col">Charges</th>
                <th scope="col" className="num">P&amp;L (net)</th>
                <th scope="col">Board at entry</th>
                <th scope="col">Tags</th>
                {canWrite && <th scope="col"><span className="sr-only">Actions</span></th>}
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => (
                <EntryRow key={entry.id} entry={entry} canWrite={canWrite} onEdit={onEdit} onRemoved={onRemoved} />
              ))}
            </tbody>
          </table>
        </ScrollBox>
      )}
    </Panel>
  )
}

function EntryRow({
  entry,
  canWrite,
  onEdit,
  onRemoved,
}: {
  entry: JournalEntry
  canWrite: boolean
  onEdit: (entry: JournalEntry) => void
  onRemoved: (id: string) => void
}) {
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  const name = `${entry.side} ${entry.quantity} ${entry.symbol} entered ${istWhen(entry.entered_at)}`

  async function remove() {
    setBusy(true)
    setFailure(null)
    try {
      await removeJournalEntry(entry.id)
      onRemoved(entry.id)
    } catch (err) {
      setFailure(err instanceof ApiError ? err.message : 'The entry could not be removed.')
      setBusy(false)
    }
  }

  return (
    <tr>
      <td>{istWhen(entry.entered_at)}</td>
      <td>
        <Link href={`/markets/stock?symbol=${encodeURIComponent(entry.symbol)}`}>{entry.symbol}</Link>
        {entry.notes && <small>{entry.notes}</small>}
      </td>
      <td>
        {entry.side === 'long' ? 'Long' : 'Short'}
        <small>{INSTRUMENT_LABELS[entry.instrument]}</small>
      </td>
      <td className="num">{entry.quantity.toLocaleString('en-IN')}</td>
      <td className="num">{formatPrice(entry.entry_price)}</td>
      <td className="num">
        {entry.exit_price !== null ? (
          <>
            {formatPrice(entry.exit_price)}
            <small>{istWhen(entry.exited_at)}</small>
          </>
        ) : (
          'Open'
        )}
      </td>
      <td className={`num ${tone(entry.gross_pnl)}`}>{formatPnl(entry.gross_pnl)}</td>
      <td className="entry-words">{chargesText(entry)}</td>
      <td className={`num ${tone(entry.net_pnl)}`}>
        {entry.net_pnl !== null ? formatPnl(entry.net_pnl) : (entry.exit_price === null ? 'Open' : '—')}
      </td>
      <td className="entry-words">{contextText(entry.screener_context, entry.screener_context_note)}</td>
      <td>{entry.tags.length ? entry.tags.join(', ') : '—'}</td>
      {canWrite && (
        <td>
          <div className="entry-actions">
            {confirming ? (
              <>
                <span>Remove this entry?</span>
                <button type="button" className="btn btn-small" onClick={() => void remove()} disabled={busy} aria-label={`Yes, remove ${name}`}>
                  Yes, remove
                </button>
                <button type="button" className="btn btn-small" onClick={() => setConfirming(false)} disabled={busy}>
                  Keep
                </button>
              </>
            ) : (
              <>
                <button type="button" className="btn btn-small" onClick={() => onEdit(entry)} aria-label={`Edit ${name}`}>
                  Edit
                </button>
                <button type="button" className="btn btn-small" onClick={() => setConfirming(true)} aria-label={`Remove ${name}`}>
                  Remove
                </button>
              </>
            )}
          </div>
          {failure && (
            <p role="alert" className="down">
              {failure}
            </p>
          )}
        </td>
      )}
    </tr>
  )
}
