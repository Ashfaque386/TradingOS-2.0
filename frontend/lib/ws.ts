'use client'

// WebSocket hook for the real backend channels (activity-feed, agent-logs,
// organization-events, sign-off-queue, ticks -- src/api/routes/websockets.py).
// Auth goes over a `?ticket=` query param, not a header: browsers cannot set
// custom headers on a WebSocket upgrade request. The ticket is bought with the
// access token (POST /auth/ws-ticket), is good for seconds and for one
// connection, so the access token itself never sits in a URL, a proxy log or
// the browser's history.

import { useEffect, useEffectEvent, useState } from 'react'
import { API_BASE_URL, getWsTicket } from './api'

// `new URL()` below requires an absolute string (unlike `fetch`, it has no
// implicit base to resolve a relative one against) -- when API_BASE_URL is
// deliberately empty (same-origin deployment, e.g. the all-in-one image's
// bundled nginx reverse proxy, which serves the frontend and backend from
// one origin), fall back to the page's own origin at connect time instead
// of a relative string that would throw.
// `||`, not `??`: an image built for a same-origin proxy passes the build argument as an empty string.
const WS_BASE_URL =
  process.env.NEXT_PUBLIC_WS_URL ||
  (API_BASE_URL || (typeof window !== 'undefined' ? window.location.origin : '')).replace(
    /^http/,
    'ws',
  )

export type WsStatus = 'connecting' | 'open' | 'closed'

/**
 * Subscribes to a backend WebSocket channel for the lifetime of the
 * component. Reconnects with exponential backoff (capped at 15s) on any
 * drop, including an auth failure after token refresh -- a fresh ticket is
 * bought on every (re)connect attempt, since a ticket works once.
 */
export function useWebSocketChannel<T = unknown>(
  path: string,
  params: Record<string, string>,
  onMessage: (data: T) => void,
): WsStatus {
  const [status, setStatus] = useState<WsStatus>('connecting')
  // The handler from the latest render, without reconnecting when it changes.
  const deliver = useEffectEvent((data: T) => onMessage(data))

  const paramsKey = JSON.stringify(params)

  useEffect(() => {
    let cancelled = false
    let socket: WebSocket | null = null
    let retryDelayMs = 1000
    let retryTimer: ReturnType<typeof setTimeout> | undefined

    function scheduleRetry() {
      if (cancelled) return
      setStatus('closed')
      retryTimer = setTimeout(() => void connect(), retryDelayMs)
      retryDelayMs = Math.min(retryDelayMs * 2, 15000)
    }

    async function connect() {
      if (cancelled) return
      setStatus('connecting')
      let ticket: string
      try {
        ticket = await getWsTicket()
      } catch {
        // Not signed in (yet), or the server could not be reached: try again later.
        scheduleRetry()
        return
      }
      if (cancelled) return
      // WS routes are mounted under the same /api/v1 prefix as every REST
      // route (src/api/router.py includes websockets.router into api_router).
      const url = new URL(`${WS_BASE_URL}/api/v1${path}`)
      const parsedParams = JSON.parse(paramsKey) as Record<string, string>
      Object.entries(parsedParams).forEach(([key, value]) => url.searchParams.set(key, value))
      url.searchParams.set('ticket', ticket)

      socket = new WebSocket(url.toString())

      socket.onopen = () => {
        if (cancelled) return
        retryDelayMs = 1000
        setStatus('open')
      }
      socket.onmessage = (event) => {
        if (cancelled) return
        try {
          deliver(JSON.parse(event.data as string))
        } catch {
          // non-JSON payload -- ignore rather than crash the socket handler
        }
      }
      socket.onclose = () => {
        scheduleRetry()
      }
      socket.onerror = () => {
        socket?.close()
      }
    }

    void connect()

    return () => {
      cancelled = true
      if (retryTimer) clearTimeout(retryTimer)
      socket?.close()
    }
  }, [path, paramsKey])

  return status
}
