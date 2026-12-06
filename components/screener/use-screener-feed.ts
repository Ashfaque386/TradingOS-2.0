'use client'

import { useCallback, useEffect, useRef } from 'react'
import type { ScreenerStatus } from '@/lib/api'
import { type ScreenerWsMessage, wsMessageIsNews } from '@/lib/screener-board'
import { useQuery } from '@/lib/use-query'
import { useWebSocketChannel } from '@/lib/ws'

type Fed = { status: ScreenerStatus; as_of: string | null; final?: boolean }

/**
 * A Screener response (board or overview) kept current: fetched once, again when /ws/screener says
 * the status or the board changed, and every minute as a fallback while the channel is down.
 */
export function useScreenerFeed<T extends Fed>(key: string, fetcher: () => Promise<T>) {
  const query = useQuery(key, fetcher, { intervalMs: 60_000 })
  const current = useRef<T | null>(null)
  useEffect(() => {
    current.current = query.data ?? null
  }, [query.data])
  const { refresh } = query
  const onMessage = useCallback(
    (message: ScreenerWsMessage) => {
      if (wsMessageIsNews(message, current.current)) void refresh()
    },
    [refresh],
  )
  const channel = useWebSocketChannel<ScreenerWsMessage>('/ws/screener', {}, onMessage)
  return { ...query, channel }
}
