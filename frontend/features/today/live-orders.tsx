'use client'

import { useEffect, useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty } from '@/components/ui/panel'
import { type LiveOrder, approveLiveOrder, declineLiveOrder } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { countdown, ordered, outcome, secondsLeft, wordsMatch } from '@/lib/live-orders'

// Live mode's orders (Phase 7). A live entry waits here for a yes that names it: its exact words,
// typed. Its exits go with that yes, at once. Below, what happened to the day's other tickets.
export function LiveOrders({
  orders,
  mayDecide,
  onChanged,
}: {
  orders: LiveOrder[]
  mayDecide: boolean
  onChanged: () => void
}) {
  const [now, setNow] = useState(() => Date.now())
  const { waiting, done } = ordered(orders)
  useEffect(() => {
    if (waiting.length === 0) return
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [waiting.length])

  return (
    <div className="live-orders">
      {waiting.length === 0 ? (
        <Empty>No live order is waiting for you.</Empty>
      ) : (
        <ul className="live-waiting">
          {waiting.map((o) => (
            <WaitingOrder key={o.id} order={o} left={secondsLeft(o, now)} mayDecide={mayDecide} onChanged={onChanged} />
          ))}
        </ul>
      )}
      {done.length > 0 && (
        <ul className="live-done" aria-label="Today's other live orders">
          {done.map((o) => (
            <li key={o.id} data-status={o.status}>
              <span className="live-done-what">{o.kind === 'exit' ? 'Exit: ' : ''}{o.side === 'buy' ? 'Buy' : 'Sell'} {o.quantity} {o.symbol}</span>
              <span className="live-done-how">{outcome(o)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function WaitingOrder({
  order,
  left,
  mayDecide,
  onChanged,
}: {
  order: LiveOrder
  left: number | null
  mayDecide: boolean
  onChanged: () => void
}) {
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<string | null>(null)
  const inputId = `words-${order.id}`
  const matches = wordsMatch(typed, order.phrase)
  const late = left === 0

  async function act(approve: boolean) {
    setBusy(true)
    setError(null)
    try {
      const after = approve ? await approveLiveOrder(order.id, typed) : await declineLiveOrder(order.id)
      setResult(outcome(after))
      onChanged()
    } catch (err) {
      setError(messageOf(err, approve ? 'Could not send it.' : 'Could not decline it.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <li className="live-ticket">
      <p className="live-ticket-words">{order.words}</p>
      <p className="live-ticket-clock" aria-live="polite">
        {left === null ? '' : late ? 'Its time is up: it will not be sent.' : `Expires in ${countdown(left)}`}
      </p>
      {result ? (
        <p className="live-ticket-result">{result}</p>
      ) : mayDecide ? (
        <form
          className="live-ticket-form"
          onSubmit={(e) => {
            e.preventDefault()
            if (matches && !late) void act(true)
          }}
        >
          <label htmlFor={inputId}>
            To send it, type <b className="live-phrase">{order.phrase}</b>
          </label>
          <input
            id={inputId}
            className="field-box"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            autoComplete="off"
            spellCheck={false}
            disabled={busy || late}
          />
          <div className="live-actions">
            <button type="submit" className="btn btn-primary" disabled={!matches || busy || late}>
              Send to the broker
            </button>
            <button type="button" className="btn" disabled={busy || late} onClick={() => void act(false)}>
              Don&apos;t send
            </button>
          </div>
        </form>
      ) : (
        <p className="note">An administrator or a risk manager approves or declines it.</p>
      )}
      {error && <ErrorNotice message={error} />}
    </li>
  )
}
