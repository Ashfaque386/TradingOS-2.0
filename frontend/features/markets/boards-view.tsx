'use client'

import Link from 'next/link'
import { useId, useState } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { type ScreenerBoard, type ScreenerBoardRow, getScreenerBoard } from '@/lib/api'
import { many, rupees } from '@/lib/format'
import { boardNotices, componentBars, findStocks, formatIstTime, formatScore, offBoardReasons } from '@/lib/screener-board'
import { stockHref } from '@/lib/stock-view'
import { ComponentBars, RankChangeText, ScreenerNow } from './screener-parts'
import { useScreenerFeed } from './use-screener-feed'

export function BoardsView() {
  const feed = useScreenerFeed('screener:board', getScreenerBoard)
  const board = feed.data
  if (!board) {
    return feed.error ? (
      <ErrorNotice message={`The board could not be loaded: ${feed.error}`} onRetry={() => void feed.refresh()} />
    ) : (
      <Empty role="status">Loading the boards…</Empty>
    )
  }
  return (
    <>
      <ScreenerNow status={board.status} asOf={board.as_of} channel={feed.channel} notices={boardNotices(board)} />
      {feed.error && (
        <ErrorNotice
          message={`The board could not be refreshed (${feed.error}). Shown: the board as of ${formatIstTime(board.as_of)}.`}
          onRetry={() => void feed.refresh()}
        />
      )}
      {board.as_of && (
        <div className="cols cols-half">
          <BoardTable side="bullish" rows={board.bullish} />
          <BoardTable side="bearish" rows={board.bearish} />
        </div>
      )}
      <FindStock board={board} />
    </>
  )
}

function BoardTable({ side, rows }: { side: 'bullish' | 'bearish'; rows: ScreenerBoardRow[] }) {
  const bullish = side === 'bullish'
  const title = bullish ? 'Bullish board' : 'Bearish board'
  return (
    <Panel
      title={<><span className={bullish ? 'up' : 'down'} aria-hidden="true">{bullish ? '▲' : '▼'}</span> {title}</>}
      note={`${bullish ? 'Rising' : 'Falling'}, with the structure and the day’s average price agreeing. The strongest first, out of 100.`}
    >
      {rows.length === 0 ? (
        <Empty>No stock is on the {side} board this minute.</Empty>
      ) : (
        <div className="table-wrap" role="region" aria-label={`${title}, scrolls sideways`} tabIndex={0}>
          <table className="data-table board-table">
            <caption className="sr-only">{title}: rank, change since the minute before, stock and sector, strength, its five parts, and the last price</caption>
            <thead>
              <tr>
                <th scope="col">Rank</th>
                <th scope="col"><span className="sr-only">Change in rank</span></th>
                <th scope="col">Stock</th>
                <th scope="col" className="num">Strength</th>
                <th scope="col" className="wide-only">Made of <span className="sr-only">open interest, momentum, price action, volume and volatility</span></th>
                <th scope="col" className="num">Last price</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.symbol}>
                  <td className="board-rank">{row.rank}</td>
                  <td className="board-move"><RankChangeText rank={row.rank} previous={row.previous_rank} /></td>
                  <td>
                    <Link href={stockHref(row.symbol)}>{row.symbol}</Link>
                    <small>{row.sector ?? 'No sector recorded'}</small>
                  </td>
                  <td className={`num board-score ${bullish ? 'up' : 'down'}`}>{formatScore(row.score)}</td>
                  <td className="wide-only">
                    <ComponentBars bars={componentBars(row.components, row.missing)} />
                    {row.missing.length > 0 && <small>Not computed: {row.missing.join(', ')}</small>}
                  </td>
                  <td className="num">{rupees(row.last_price, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && <p className="note board-key wide-only">Bars, left to right: open interest, momentum, price action, volume, volatility.</p>}
    </Panel>
  )
}

function FindStock({ board }: { board: ScreenerBoard }) {
  const [query, setQuery] = useState('')
  const inputId = useId()
  const results = findStocks(board, query)
  const reasons = offBoardReasons(board.off_board)
  const offCount = Object.keys(board.off_board).length

  return (
    <Panel
      title="Find a stock"
      note={`Where any screened stock stands: its rank, or why it is on neither board.${offCount > 0 ? ` ${many(offCount, 'stock is', 'stocks are')} on neither board this minute.` : ''}`}
    >
      <div className="find-stock">
        <div>
          <div className="fields">
            <label htmlFor={inputId}>
              Symbol
              <input id={inputId} type="search" className="field-box" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="RELIANCE" autoComplete="off" spellCheck={false} />
            </label>
          </div>
          {query.trim() !== '' && (
            <ul className="stand-list" aria-label="Matching stocks" aria-live="polite">
              {results.length === 0 ? (
                <li>No screened stock matches “{query.trim().toUpperCase()}”.</li>
              ) : (
                results.map((stock) => (
                  <li key={stock.symbol}>
                    <Link href={stockHref(stock.symbol)}>{stock.symbol}</Link>
                    <span>
                      {stock.where === 'off'
                        ? `On neither board: ${stock.reason}`
                        : `${stock.where === 'bullish' ? 'Bullish' : 'Bearish'} board, rank ${stock.rank}, strength ${formatScore(stock.score)}`}
                    </span>
                  </li>
                ))
              )}
            </ul>
          )}
        </div>
        {reasons.length > 0 && (
          <div>
            <h3>Why stocks are left off</h3>
            <ul className="reason-list" aria-label="Why stocks are on neither board">
              {reasons.map(({ reason, count }) => (
                <li key={reason}>
                  <span>{reason}</span>
                  <b>{count}</b>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Panel>
  )
}
