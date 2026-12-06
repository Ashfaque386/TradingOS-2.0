'use client'

import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { useEffect, useId, useRef, useState } from 'react'
import { Bell, BellOff, ChevronLeft, ChevronRight } from 'lucide-react'
import { useAuth } from '@/components/auth/auth-provider'
import { ComponentBars, ScreenerNotices, ScreenerStatusLine } from '@/components/screener/screener-parts'
import { useScreenerFeed } from '@/components/screener/use-screener-feed'
import { useQuery } from '@/lib/use-query'
import { ErrorNotice } from '@/components/ui/error-notice'
import {
  ApiError,
  type ScreenerSymbol,
  getScreenerBoard,
  getScreenerSymbol,
  getScreenerWatchlist,
  unwatchScreenerSymbol,
  watchScreenerSymbol,
} from '@/lib/api'
import { can } from '@/lib/permissions'
import {
  boardNotices,
  boardOrder,
  componentBars,
  formatDay,
  formatIstTime,
  formatPrice,
  formatRatio,
  formatScore,
  neighbours,
} from '@/lib/screener-board'
import { blockName, chartLayout, chartSummary, liquidityName } from '@/lib/screener-chart'

const SYMBOL = /^[A-Z0-9&_-]{1,20}$/

function chartHref(symbol: string) {
  return `/screener/chart?symbol=${encodeURIComponent(symbol)}`
}

export function OrderBlockChartView() {
  const params = useSearchParams()
  const router = useRouter()
  const raw = (params.get('symbol') ?? '').trim().toUpperCase()
  const symbol = SYMBOL.test(raw) ? raw : ''
  const boardFeed = useScreenerFeed('screener:board', getScreenerBoard)
  const board = boardFeed.data
  const order = board ? boardOrder(board) : []
  const { previous, next } = neighbours(order, symbol)
  const live = board?.status.state === 'running'
  const detail = useScreenerSymbol(symbol, live)

  return (
    <>
      {board && <ScreenerStatusLine status={board.status} asOf={board.as_of} checkedAt={boardFeed.lastUpdated} channel={boardFeed.channel} />}
      {board && <ScreenerNotices notices={boardNotices(board).filter((n) => n.id.startsWith('state-') || n.id === 'final' || n.id === 'not-live')} />}

      <ChartSearch key={symbol} symbol={symbol} order={order} previous={previous} next={next} onGo={(wanted) => router.push(chartHref(wanted))} />

      {!symbol ? (
        <ChooseStock board={board ?? null} invalid={raw !== '' && !symbol} raw={raw} />
      ) : detail.data && detail.data.symbol === symbol ? (
        <>
          {detail.error && <ErrorNotice message={`Could not refresh ${symbol}: ${detail.error}`} onRetry={() => void detail.refresh()} />}
          <SymbolDetail data={detail.data} />
        </>
      ) : detail.error ? (
        <ErrorNotice message={detail.error} onRetry={() => void detail.refresh()} />
      ) : (
        <p role="status" className="screener-muted text-sm">Loading {symbol}…</p>
      )}
    </>
  )
}

/** The symbol box and the previous/next links. Keyed by the symbol, so the box resets to it. */
function ChartSearch({
  symbol,
  order,
  previous,
  next,
  onGo,
}: {
  symbol: string
  order: string[]
  previous: string | null
  next: string | null
  onGo: (symbol: string) => void
}) {
  const inputId = useId()
  const listId = useId()
  const [draft, setDraft] = useState(symbol)
  return (
    <form
      className="screener-chart-tools"
      role="search"
      aria-label="Choose a stock"
      onSubmit={(event) => {
        event.preventDefault()
        const wanted = draft.trim().toUpperCase()
        if (SYMBOL.test(wanted)) onGo(wanted)
      }}
    >
      <div className="screener-search mt-0">
        <label htmlFor={inputId}>
          Stock
          <input
            id={inputId}
            list={listId}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="e.g. RELIANCE"
            autoComplete="off"
            spellCheck={false}
          />
        </label>
        <datalist id={listId}>
          {order.map((s) => (
            <option key={s} value={s} />
          ))}
        </datalist>
        <button type="submit" className="screener-button">Show chart</button>
      </div>
      <nav aria-label="Previous and next stock" className="flex gap-2">
        <StepLink symbol={previous} label="Previous stock" icon="previous" />
        <StepLink symbol={next} label="Next stock" icon="next" />
      </nav>
    </form>
  )
}

/** One stock's detail, fetched again every minute while the session is live (a past one does not change). */
function useScreenerSymbol(symbol: string, live: boolean) {
  return useQuery(`screener:symbol:${symbol}`, () => getScreenerSymbol(symbol), {
    enabled: symbol !== '',
    intervalMs: live ? 60_000 : undefined,
  })
}

function StepLink({ symbol, label, icon }: { symbol: string | null; label: string; icon: 'previous' | 'next' }) {
  const Icon = icon === 'previous' ? ChevronLeft : ChevronRight
  if (!symbol) {
    return (
      <span className="screener-button" aria-disabled="true" style={{ opacity: 0.45 }}>
        {icon === 'previous' && <Icon className="size-4" aria-hidden="true" />}
        {label}
        {icon === 'next' && <Icon className="size-4" aria-hidden="true" />}
      </span>
    )
  }
  return (
    <Link className="screener-button" href={chartHref(symbol)} aria-label={`${label}: ${symbol}`}>
      {icon === 'previous' && <Icon className="size-4" aria-hidden="true" />}
      {symbol}
      {icon === 'next' && <Icon className="size-4" aria-hidden="true" />}
    </Link>
  )
}

function ChooseStock({ board, invalid, raw }: { board: { bullish: { symbol: string }[]; bearish: { symbol: string }[] } | null; invalid: boolean; raw: string }) {
  const top = board ? [...board.bullish.slice(0, 5), ...board.bearish.slice(0, 5)].map((r) => r.symbol) : []
  return (
    <section className="screener-empty" aria-label="No stock chosen">
      <p className="eyebrow">CHOOSE A STOCK</p>
      <div className="screener-empty-body">
        {invalid && <p>“{raw}” is not a stock symbol. Symbols are letters, digits, &amp;, - and _.</p>}
        <p>Type a symbol above, or pick one from the boards. The chart shows the session&apos;s one-minute candles with the order blocks, liquidity levels, support and resistance the Screener found.</p>
        {top.length > 0 && (
          <ul className="screener-reasons" aria-label="On the boards now">
            {top.map((s) => (
              <li key={s}>
                <Link href={chartHref(s)} className="underline underline-offset-2">{s}</Link>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(fallback)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setWidth(Math.max(280, Math.round(el.getBoundingClientRect().width)))
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  return [ref, width] as const
}

const DIRECTION_WORD: Record<number, string> = { 1: 'Bullish', [-1]: 'Bearish', 0: 'No clear direction' }

/**
 * Watching a stock sends a `scanner` alert (to the channels subscribed to Screener alerts in Settings)
 * when its price reaches one of its order blocks. A reader sees whether it is watched.
 */
function WatchToggle({ symbol }: { symbol: string }) {
  const { user } = useAuth()
  const canWrite = can(user?.role, 'POST /api/v1/screener/watchlist')
  const watchlist = useQuery('screener:watchlist', getScreenerWatchlist)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  if (!watchlist.data) return watchlist.error ? <p className="screener-muted text-xs">The watchlist could not be loaded.</p> : null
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
    <div className="screener-watch">
      {canWrite ? (
        <button type="button" className="screener-button" aria-pressed={watched} onClick={() => void toggle()} disabled={busy}>
          {watched ? <BellOff className="size-4" aria-hidden="true" /> : <Bell className="size-4" aria-hidden="true" />}
          {watched ? `Stop watching ${symbol}` : `Watch ${symbol}`}
        </button>
      ) : (
        watched && <span className="screener-muted text-xs">Watched</span>
      )}
      <span className="screener-muted text-xs">
        {watched
          ? 'Watched: a Screener alert when the price reaches one of its order blocks (Settings > Notification channels, “Screener alerts”).'
          : 'Not watched.'}
      </span>
      {failure && (
        <span role="alert" className="journal-error text-xs">
          {failure}
        </span>
      )}
    </div>
  )
}

function SymbolDetail({ data }: { data: ScreenerSymbol }) {
  const headingId = useId()
  const [boxRef, width] = useWidth<HTMLDivElement>(900)
  const height = width < 600 ? 300 : 400
  const layout = chartLayout(data, width, height)
  const live = data.source === 'live'
  const score = data.score

  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>
        {data.symbol}
        <span className="screener-muted text-xs font-normal">
          {live ? `Live session, as of ${formatIstTime(data.as_of)}` : `Session of ${formatDay(data.source)}, not live`}
        </span>
      </h2>
      <WatchToggle symbol={data.symbol} />

      <dl className="screener-facts">
        <div><dt>Last price</dt><dd>{formatPrice(data.last_price)}</dd></div>
        <div><dt>VWAP</dt><dd>{formatPrice(data.vwap)}</dd></div>
        <div><dt>ATR (1 min)</dt><dd>{formatRatio(data.atr_1m)}</dd></div>
        <div>
          <dt>Score</dt>
          <dd>
            {formatScore(score.score)}
            {score.score === null || score.state !== 'scored' ? <span className="screener-missing">{score.reason}</span> : null}
          </dd>
        </div>
        <div>
          <dt>Direction</dt>
          <dd className={score.direction > 0 ? 'text-bull' : score.direction < 0 ? 'text-bear' : undefined}>
            {score.direction > 0 ? '▲ ' : score.direction < 0 ? '▼ ' : ''}
            {DIRECTION_WORD[score.direction] ?? 'No clear direction'}
          </dd>
        </div>
        <div><dt>Efficiency ratio</dt><dd>{formatRatio(score.efficiency_ratio)}</dd></div>
        <div><dt>Relative volume</dt><dd>{formatRatio(score.rvol)}</dd></div>
        <div>
          <dt>Components</dt>
          <dd><ComponentBars bars={componentBars(score.components, score.missing)} /></dd>
        </div>
      </dl>

      <div ref={boxRef} className="mt-4">
        {layout ? (
          <svg className="screener-svg" viewBox={`0 0 ${layout.width} ${layout.height}`} width={layout.width} height={layout.height} role="img" aria-label={chartSummary(data)}>
            {layout.priceTicks.map((t) => (
              <g key={`p${t.label}`}>
                <line className="grid" x1={layout.plot.left} x2={layout.plot.right} y1={t.y} y2={t.y} />
                <text x={layout.plot.right + 6} y={t.y + 3}>{t.label}</text>
              </g>
            ))}
            {layout.timeTicks.map((t) => (
              <text key={`t${t.x}`} x={t.x} y={layout.plot.bottom + 16} textAnchor="middle">{t.label}</text>
            ))}
            {layout.zones.map((z, i) => (
              <rect
                key={`z${i}`}
                className={`${z.direction > 0 ? 'zone-demand' : 'zone-supply'}${z.status === 'mitigated' ? ' zone-mitigated' : ''}`}
                x={z.x1}
                y={Math.min(z.y1, z.y2)}
                width={Math.max(z.x2 - z.x1, 1)}
                height={Math.max(Math.abs(z.y2 - z.y1), 1)}
              >
                <title>{z.label}</title>
              </rect>
            ))}
            {layout.levels.map((l, i) => (
              <line key={`l${i}`} className={`line-${l.tone} dashed`} x1={l.x1} x2={l.x2} y1={l.y} y2={l.y}>
                <title>{`${l.label} at ${formatPrice(l.price)}`}</title>
              </line>
            ))}
            {layout.liquidity.map((l, i) => (
              <line key={`q${i}`} className={`line-liquidity${l.dashed ? ' dashed' : ''}`} x1={l.x1} x2={l.x2} y1={l.y} y2={l.y}>
                <title>{`${l.label} at ${formatPrice(l.price)}`}</title>
              </line>
            ))}
            {layout.candles.map((c) => (
              <g key={c.index} className={c.up ? 'candle-up' : 'candle-down'}>
                <line x1={c.x} x2={c.x} y1={c.yHigh} y2={c.yLow} />
                <rect x={c.x - c.width / 2} y={c.yTop} width={c.width} height={Math.max(c.yBottom - c.yTop, 1)} />
              </g>
            ))}
          </svg>
        ) : (
          <p className="screener-muted text-sm">No bars to draw.</p>
        )}
      </div>
      <div className="screener-legend" aria-hidden="true">
        <span><i style={{ borderColor: 'var(--bull)' }} />Rising candle / demand block</span>
        <span><i style={{ borderColor: 'var(--bear)' }} />Falling candle / supply block</span>
        <span><i style={{ borderColor: 'var(--liquidity)' }} />Liquidity (dashed: swept or broken)</span>
        <span><i style={{ borderColor: 'var(--level-support)', borderTopStyle: 'dashed' }} />Support</span>
        <span><i style={{ borderColor: 'var(--level-resistance)', borderTopStyle: 'dashed' }} />Resistance</span>
      </div>
      {layout && layout.offChart.length > 0 && (
        <p className="screener-muted mt-2 text-xs">
          Outside the price range drawn: {layout.offChart.map((o) => `${o.label} at ${formatPrice(o.price)} (${o.side})`).join('; ')}.
        </p>
      )}

      <LevelTables data={data} />
    </section>
  )
}

function LevelTables({ data }: { data: ScreenerSymbol }) {
  const levels = [
    ...data.resistance.map((l) => ({ side: 'Resistance', ...l })),
    ...data.support.map((l) => ({ side: 'Support', ...l })),
  ]
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <SmallTable
        title="Order blocks"
        empty="No order block in this session."
        head={['Block', 'Zone', 'Formed', 'Tested', 'Mitigated']}
        rows={data.order_blocks.map((b) => [
          blockName(b),
          `${formatPrice(b.bottom)} – ${formatPrice(b.top)}`,
          b.prior_session ? 'previous session' : formatIstTime(b.formed_at),
          formatIstTime(b.tested_at),
          formatIstTime(b.mitigated_at),
        ])}
      />
      <SmallTable
        title="Liquidity"
        empty="No liquidity level in this session."
        head={['Level', 'Side', 'Price', 'Status', 'Since', 'Event']}
        rows={data.liquidity.map((l) => [
          liquidityName(l.kind),
          l.side === 'buy' ? 'Buy side (above)' : 'Sell side (below)',
          formatPrice(l.level),
          l.status,
          l.known_at ? formatIstTime(l.known_at) : 'before the open',
          formatIstTime(l.event_at),
        ])}
      />
      <SmallTable
        title="Support and resistance"
        empty="No level near the last price."
        head={['Side', 'Price', 'Why']}
        rows={levels.map((l) => [l.side, formatPrice(l.price), l.reasons.join(', ')])}
      />
      <SmallTable
        title="Structure"
        empty="No break of structure in this session."
        head={['Event', 'Direction', 'Level', 'At']}
        rows={data.structure.map((e) => [
          e.kind === 'choch' ? 'Change of character' : 'Break of structure',
          e.direction > 0 ? '▲ Bullish' : '▼ Bearish',
          formatPrice(e.level),
          formatIstTime(e.at),
        ])}
      />
    </div>
  )
}

function SmallTable({ title, head, rows, empty }: { title: string; head: string[]; rows: string[][]; empty: string }) {
  const headingId = useId()
  return (
    <div className="min-w-0">
      <h3 id={headingId} className="text-sm font-semibold text-foreground">{title}</h3>
      {rows.length === 0 ? (
        <p className="screener-muted mt-1 text-xs">{empty}</p>
      ) : (
        <div className="screener-scroll" role="region" aria-labelledby={headingId} tabIndex={0}>
          <table className="screener-table">
            <thead>
              <tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
