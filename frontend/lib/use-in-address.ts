'use client'

import { useSearchParams } from 'next/navigation'
import { useState } from 'react'

/**
 * A choice kept in the address (`?agent=risk-manager`), so a link or a search opens it. The page changes
 * at the click and the address follows: read back from the address, the choice arrives a moment later, and
 * until then a second click would land on whatever was open before.
 */
export function useInAddress(key: string): [string | null, (value: string | null) => void] {
  const there = useSearchParams().get(key)
  const [last, setLast] = useState(there)
  const [value, setValue] = useState(there)
  // The address changed: by the click below, which it only repeats, or by a link opened on this page.
  if (last !== there) {
    setLast(there)
    setValue(there)
  }
  const choose = (next: string | null) => {
    setValue(next)
    window.history.replaceState(null, '', next === null ? window.location.pathname : `?${key}=${encodeURIComponent(next)}`)
  }
  return [value, choose]
}
