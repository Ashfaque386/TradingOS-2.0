'use client'

import { type KeyboardEvent, useId, useState } from 'react'
import { Search } from 'lucide-react'
import { type StockChoice, findChoices, isSymbol } from '@/lib/stock-view'

/** Find a stock by its name or its symbol: arrow keys and Enter, or a click. A symbol no list holds can
 * still be opened, since the data lake may have prices for it. */
export function StockSearch({ choices, onChoose }: { choices: StockChoice[]; onChoose: (symbol: string) => void }) {
  const listId = useId()
  const [typed, setTyped] = useState('')
  const [open, setOpen] = useState(false)
  const [at, setAt] = useState(0)
  const found = findChoices(choices, typed)
  const wanted = typed.trim().toUpperCase()
  const extra = isSymbol(wanted) && !found.some((c) => c.symbol === wanted) ? wanted : null
  const options = [...found.map((c) => c.symbol), ...(extra ? [extra] : [])]
  const shown = open && typed.trim() !== ''

  const choose = (symbol: string | undefined) => {
    if (!symbol) return
    setOpen(false)
    setTyped('')
    onChoose(symbol)
  }
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      setOpen(true)
      if (options.length) setAt((i) => (i + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length)
    } else if (event.key === 'Enter') {
      event.preventDefault()
      choose(options[Math.min(at, options.length - 1)])
    } else if (event.key === 'Escape') setOpen(false)
  }

  return (
    <div className="stock-search" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false) }}>
      <Search aria-hidden="true" />
      <input
        type="text"
        role="combobox"
        aria-label="Find a stock"
        aria-expanded={shown}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={shown && options.length ? `${listId}-${Math.min(at, options.length - 1)}` : undefined}
        className="field-box"
        placeholder="Name or symbol"
        autoComplete="off"
        spellCheck={false}
        value={typed}
        onChange={(event) => { setTyped(event.target.value); setAt(0); setOpen(true) }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      <ul id={listId} role="listbox" aria-label="Stocks found" hidden={!shown}>
        {found.map((choice, i) => (
          <li key={choice.symbol} id={`${listId}-${i}`} role="option" aria-selected={i === at} onMouseDown={(event) => event.preventDefault()} onMouseEnter={() => setAt(i)} onClick={() => choose(choice.symbol)}>
            <b>{choice.symbol}</b>
            <span>{choice.name || choice.kind}</span>
          </li>
        ))}
        {extra && (
          <li id={`${listId}-${found.length}`} role="option" aria-selected={at >= found.length} onMouseDown={(event) => event.preventDefault()} onMouseEnter={() => setAt(found.length)} onClick={() => choose(extra)}>
            <b>{extra}</b>
            <span>Open it anyway: it is on no list here</span>
          </li>
        )}
        {options.length === 0 && <li role="option" aria-selected={false} aria-disabled="true"><span>No stock matches “{typed.trim()}”.</span></li>}
      </ul>
    </div>
  )
}
