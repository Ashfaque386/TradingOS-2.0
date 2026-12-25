'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { Switch } from '@/components/ui/switch'
import { ApiError, getScreenerWatchlist, unwatchScreenerSymbol, watchScreenerSymbol } from '@/lib/api'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

/**
 * Watching a stock sends a Screener alert (to the channels subscribed to them in Settings) when its
 * price reaches one of its order blocks. A reader sees whether it is watched.
 */
export function WatchToggle({ symbol }: { symbol: string }) {
  const { user } = useAuth()
  const canWrite = can(user?.role, 'POST /api/v1/screener/watchlist')
  const watchlist = useQuery('screener:watchlist', getScreenerWatchlist)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  if (!watchlist.data) return watchlist.error ? <p className="note">The watchlist could not be loaded.</p> : null
  const watched = watchlist.data.some((w) => w.symbol === symbol)

  async function toggle() {
    setBusy(true)
    setFailure(null)
    try {
      if (watched) await unwatchScreenerSymbol(symbol)
      else await watchScreenerSymbol(symbol)
      await watchlist.refresh()
    } catch (err) {
      setFailure(err instanceof ApiError ? err.message : 'The watchlist could not be changed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel watch" aria-label="Watchlist">
      <div>
        <b>{watched ? `${symbol} is watched` : `${symbol} is not watched`}</b>
        <p className="note">
          {watched ? 'An alert is sent when its price reaches one of its order blocks (Settings > Notification channels).' : 'Watch it to be told when its price reaches one of its order blocks.'}
        </p>
        {failure && <p role="alert" className="note down">{failure}</p>}
      </div>
      {canWrite && <Switch label={`Watch ${symbol}`} checked={watched} disabled={busy} onChange={() => void toggle()} />}
    </section>
  )
}
