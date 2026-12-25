'use client'

import { useEffect, useState } from 'react'

/** An element's own width in pixels, kept up to date, for a drawing whose text must not shrink with it. */
export function useWidth<T extends HTMLElement>(fallback: number, least = 240) {
  // Held as state, not a ref: many a drawing is mounted only once its figures have arrived.
  const [el, setEl] = useState<T | null>(null)
  const [width, setWidth] = useState(fallback)
  useEffect(() => {
    if (!el) return
    const measure = () => setWidth(Math.max(least, Math.round(el.getBoundingClientRect().width)))
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [el, least])
  return [setEl, width] as const
}
