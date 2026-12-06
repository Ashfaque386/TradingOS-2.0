'use client'

import Link from 'next/link'
import { useId, useState } from 'react'
import { ArrowDownRight, ArrowUpRight } from 'lucide-react'
import { ComponentBars, RankChangeText, ScreenerNotices, ScreenerStatusLine } from '@/components/screener/screener-parts'
import { useScreenerFeed } from '@/components/screener/use-screener-feed'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type ScreenerBoard, type ScreenerBoardRow, getScreenerBoard } from '@/lib/api'
import {
  boardNotices,
  componentBars,
  findStocks,
  formatIstTime,
  formatPrice,
  formatScore,
  offBoardReasons,
} from '@/lib/screener-board'

export default function LiquidityBoardPage() {
  const feed = useScreenerFeed('screener:board', getScreenerBoard)
  const board = feed.data

  if (!board) {
    return feed.error ? (
      <ErrorNotice message={`The board could not be loaded: ${feed.error}`} onRetry={() => void feed.refresh()} />
    ) : (
      <p role="status" className="screener-muted text-sm">Loading the board…</p>
    )
  }

  return (
    <>
      <ScreenerStatusLine status={board.status} asOf={board.as_of} checkedAt={feed.lastUpdated} channel={feed.channel} />
      {feed.error && (
        <ErrorNotice
          message={`The board could not be refreshed (${feed.error}). Shown: the board as of ${formatIstTime(board.as_of)}.`}
          onRetry={() => void feed.refresh()}
        />
      )}
      <ScreenerNotices notices={boardNotices(board)} />
      {board.as_of && (
        <div className="screener-boards">
          <BoardTable side="bullish" rows={board.bullish} />
          <BoardTable side="bearish" rows={board.bearish} />
        </div>
      )}
      <FindStock board={board} />
    </>
  )
}

function BoardTable({ side, rows }: { side: 'bullish' | 'bearish'; rows: ScreenerBoardRow[] }) {
  const headingId = useId()
  const bullish = side === 'bullish'
  const Arrow = bullish ? ArrowUpRight : ArrowDownRight
  const title = bullish ? 'Bullish board' : 'Bearish board'
  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>
        <Arrow className={`size-4 ${bullish ? 'text-bull' : 'text-bear'}`} aria-hidden="true" />
        {title}
      </h2>
      <p>
        {bullish ? 'Moving up' : 'Moving down'} with structure and VWAP agreeing; the strongest first. Score 0 to 100.
      </p>
      {rows.length === 0 ? (
        <p className="screener-muted mt-3 text-xs">No stock is on the {side} board this minute.</p>
      ) : (
        <div className="screener-scroll" role="region" aria-label={`${title}, scrolls sideways`} tabIndex={0}>
          <table className="screener-table">
            <caption className="sr-only">{title}: rank, stock, score, change since the minute before, its five components, the last price and the sector</caption>
            <thead>
              <tr>
                <th scope="col" className="num">Rank</th>
                <th scope="col">Stock</th>
                <th scope="col" className="num">Score</th>
                <th scope="col">Change</th>
                <th scope="col">
                  Components <span className="sr-only">(OI, momentum, price action, volume, volatility)</span>
                </th>
                <th scope="col" className="num">Last price</th>
                <th scope="col">Sector</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.symbol}>
                  <td className="num">{row.rank}</td>
                  <td>
                    <Link href={`/screener/chart?symbol=${encodeURIComponent(row.symbol)}`}>{row.symbol}</Link>
                  </td>
                  <td className="num font-semibold">{formatScore(row.score)}</td>
                  <td><RankChangeText rank={row.rank} previous={row.previous_rank} /></td>
                  <td>
                    <ComponentBars bars={componentBars(row.components, row.missing)} />
                    {row.missing.length > 0 && <span className="screener-missing">Not computed: {row.missing.join(', ')}</span>}
                  </td>
                  <td className="num">{formatPrice(row.last_price)}</td>
                  <td className={row.sector ? undefined : 'screener-muted'}>{row.sector ?? 'Unclassified'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function FindStock({ board }: { board: ScreenerBoard }) {
  const [query, setQuery] = useState('')
  const inputId = useId()
  const headingId = useId()
  const results = findStocks(board, query)
  const reasons = offBoardReasons(board.off_board)
  const offCount = Object.keys(board.off_board).length

  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>Find a stock</h2>
      <p>
        Where any screened stock stands: its rank, or why it is on neither board.
        {offCount > 0 && ` ${offCount} ${offCount === 1 ? 'stock is' : 'stocks are'} on neither board this minute.`}
      </p>
      {reasons.length > 0 && (
        <ul className="screener-reasons" aria-label="Why stocks are on neither board">
          {reasons.map(({ reason, count }) => (
            <li key={reason}>
              {reason}: {count}
            </li>
          ))}
        </ul>
      )}
      <div className="screener-search">
        <label htmlFor={inputId}>
          Symbol
          <input
            id={inputId}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="e.g. RELIANCE"
            autoComplete="off"
            spellCheck={false}
          />
        </label>
      </div>
      {query.trim() !== '' && (
        <ul className="screener-results" aria-label="Matching stocks" aria-live="polite">
          {results.length === 0 ? (
            <li>No screened stock matches “{query.trim().toUpperCase()}”.</li>
          ) : (
            results.map((stock) => (
              <li key={stock.symbol}>
                <Link href={`/screener/chart?symbol=${encodeURIComponent(stock.symbol)}`}>{stock.symbol}</Link>
                <span>
                  {stock.where === 'off'
                    ? `On neither board: ${stock.reason}`
                    : `${stock.where === 'bullish' ? 'Bullish' : 'Bearish'} board, rank ${stock.rank}, score ${formatScore(stock.score)}`}
                </span>
              </li>
            ))
          )}
        </ul>
      )}
    </section>
  )
}
