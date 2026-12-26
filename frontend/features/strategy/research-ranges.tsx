'use client'

import { useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { type ResearchRange, getResearchRanges, saveResearchRanges } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { type RangeDraft, boundOf, draftOf, rangeProblem, rangeWords, settingValue } from '@/lib/research'
import { usePolling } from '@/lib/use-polling'

/** Which settings the research may change in a test, and how far. Its fixed steps and the AI's ideas both
 * stay inside. The capital, the losses allowed, live trading and the position's ceiling are never here. */
export function Ranges({ mayChange }: { mayChange: boolean }) {
  const [open, setOpen] = useState(false)
  return (
    <Panel
      title="What the research may try"
      note="The settings it may change in a test, and how far. It never tests outside these, and only you change the real ones."
      className={open ? undefined : 'panel-shut'}
      actions={<button type="button" className="btn" aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'}: What the research may try`} onClick={() => setOpen((is) => !is)}>{open ? 'Hide' : 'Show'}</button>}
    >
      {open && <Kept mayChange={mayChange} />}
    </Panel>
  )
}

function Kept({ mayChange }: { mayChange: boolean }) {
  const { data, error, refresh } = usePolling(getResearchRanges, { intervalMs: 300_000 })
  if (!data) return error ? <ErrorNotice message={`The ranges are not loading: ${error}`} onRetry={() => void refresh()} /> : <p role="status">Loading…</p>
  if (mayChange) return <Form ranges={data} onSaved={refresh} />
  return (
    <>
      <ul className="range-rows">
        {data.map((range) => <li key={range.key} className="range-row"><b>{range.label}</b><span>{rangeWords(range)}</span></li>)}
      </ul>
      <p className="note">An administrator changes these.</p>
    </>
  )
}

function Form({ ranges, onSaved }: { ranges: ResearchRange[]; onSaved: () => Promise<unknown> }) {
  const [drafts, setDrafts] = useState<Record<string, RangeDraft>>({})
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null)
  const draft = (range: ResearchRange) => drafts[range.key] ?? draftOf(range)
  const changed = ranges.filter((range) => JSON.stringify(draft(range)) !== JSON.stringify(draftOf(range)))
  const wrong = changed.some((range) => rangeProblem(range, draft(range)) !== null)

  const change = (range: ResearchRange, over: Partial<RangeDraft>) => {
    setSaid(null)
    setDrafts({ ...drafts, [range.key]: { ...draft(range), ...over } })
  }

  async function save() {
    setBusy(true)
    setSaid(null)
    try {
      await saveResearchRanges(Object.fromEntries(changed.map((range) => {
        const { on, low, high } = draft(range)
        return [range.key, range.choices.length > 0 ? { on, low: null, high: null } : { on, low: boundOf(low), high: boundOf(high) }]
      })))
      await onSaved()
      setDrafts({})
      setSaid({ ok: true, text: 'Saved. The next study uses them.' })
    } catch (err) {
      setSaid({ ok: false, text: messageOf(err, 'They were not saved.') })
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="ui-form" onSubmit={(event) => { event.preventDefault(); void save() }} noValidate>
      <ul className="range-rows">
        {ranges.map((range) => {
          const now = draft(range)
          const problem = rangeProblem(range, now)
          return (
            <li key={range.key} className="range-row">
              <div>
                <b>{range.label}</b>
                <small>{range.choices.length > 0 ? range.choices.join(', ') : `${settingValue(range.minimum)} to ${settingValue(range.maximum)}${range.unit ? ` ${range.unit}`.replace(' %', '%') : ''} at the very most`}</small>
                {problem && <p className="set-row-error" role="alert">{problem}</p>}
              </div>
              <div className="range-set">
                {range.choices.length === 0 && now.on && (
                  <>
                    <input className="ui-input" inputMode="decimal" aria-label={`${range.label}, lowest`} value={now.low} disabled={busy} onChange={(event) => change(range, { low: event.target.value })} />
                    <span>to</span>
                    <input className="ui-input" inputMode="decimal" aria-label={`${range.label}, highest`} value={now.high} disabled={busy} onChange={(event) => change(range, { high: event.target.value })} />
                  </>
                )}
                <Switch checked={now.on} onChange={(on) => change(range, { on })} label={`Try ${range.label}`} disabled={busy} />
              </div>
            </li>
          )
        })}
      </ul>
      <div className="panel-actions">
        <button type="submit" className="btn btn-primary" disabled={busy || changed.length === 0 || wrong}>{busy ? 'Saving…' : 'Save the ranges'}</button>
        {changed.length > 0 && <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => setDrafts({})}>Undo</button>}
        {said && <p className={said.ok ? 'saved' : 'notice-error'} role={said.ok ? 'status' : 'alert'}>{said.text}</p>}
      </div>
    </form>
  )
}
