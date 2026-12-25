'use client'

import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { useMemo } from 'react'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel } from '@/components/ui/panel'
import { TabList } from '@/components/ui/tab-list'
import { type ScreenerBoard, type ScreenerSymbol, getFoUniverse, getScreenerBoard, getScreenerSymbol } from '@/lib/api'
import { change, rupees, tone } from '@/lib/format'
import { boardNotices, boardOrder, findStocks, formatDay, formatIstTime, formatScore, neighbours } from '@/lib/screener-board'
import { SCREENER_VIEWS } from '@/lib/screener-view'
import { type StockTab, companyName, stockChoices, stockFromQuery, stockHref } from '@/lib/stock-view'
import { useQuery } from '@/lib/use-query'
import { ScreenerNow } from '../screener-parts'
import { useScreenerFeed } from '../use-screener-feed'
import { DeskView } from './desk-view'
import { StockChart } from './stock-chart'
import { StockIndicators } from './stock-indicators'
import { StockLevels } from './stock-levels'
import { StockOptions } from './stock-options'
import { StockResults } from './stock-results'
import { StockSearch } from './stock-search'
import { WatchToggle } from './watch-toggle'
import { WhereItStands } from './where-it-stands'

const TAB_LABEL: Record<StockTab, string> = { levels: 'Levels', indicators: 'Indicators', options: 'Options', results: 'Results' }

/** One stock in one place. The stock, and which part of it is open, are in the address. */
export function StockView() {
  const params = useSearchParams()
  const router = useRouter()
  const { symbol, refused, tab: asked } = stockFromQuery(params.toString())
  const boardFeed = useScreenerFeed('screener:board', getScreenerBoard)
  const board = boardFeed.data
  const universe = useQuery('fo-universe', getFoUniverse)
  const listed = useMemo(() => universe.data?.underlyings ?? [], [universe.data])
  const order = useMemo(() => (board ? boardOrder(board) : []), [board])
  const choices = useMemo(() => stockChoices(listed, order), [listed, order])
  const company = listed.find((u) => u.symbol === symbol) ?? null
  const isIndex = company?.kind === 'index'
  const live = board?.status.state === 'running'
  // The Screener charts stocks only; an index still has its indicators and its options.
  const detail = useQuery(`screener:symbol:${symbol}`, () => getScreenerSymbol(symbol), { enabled: symbol !== '' && !isIndex, intervalMs: live ? 60_000 : undefined })
  const data = detail.data?.symbol === symbol ? detail.data : null

  const go = (wanted: string) => router.push(stockHref(wanted, asked))
  const { previous, next } = neighbours(order, symbol)
  const tabs: StockTab[] = isIndex ? ['options', 'indicators'] : ['levels', 'indicators', 'options', 'results']
  const tab = tabs.includes(asked) ? asked : tabs[0]
  const tools = (
    <>
      <StockSearch key={symbol} choices={choices} onChoose={go} />
      {symbol && (
        <nav aria-label="Previous and next stock" className="stock-steps">
          <Step symbol={previous} label="Previous stock" back />
          <Step symbol={next} label="Next stock" />
        </nav>
      )}
    </>
  )

  if (!symbol) {
    const about = SCREENER_VIEWS.find((view) => view.id === 'stock')!
    return (
      <>
        <PageHeader title={about.label} actions={tools}>{about.summary}</PageHeader>
        <ChooseStock board={board} refused={refused} tab={asked} indices={listed.filter((u) => u.kind === 'index').map((u) => u.symbol)} />
      </>
    )
  }

  return (
    <>
      <PageHeader title={symbol} actions={tools}>
        {company ? `${companyName(company.name)}${isIndex ? ', index' : company.sector ? `, ${company.sector}` : ''}` : universe.data?.loaded ? 'Not on NSE’s F&O list' : undefined}
      </PageHeader>

      {board && !isIndex && (
        <ScreenerNow
          status={board.status}
          asOf={board.as_of}
          channel={boardFeed.channel}
          notices={boardNotices(board).filter((n) => n.id.startsWith('state-') || n.id === 'final' || n.id === 'not-live')}
        />
      )}
      {!isIndex && detail.error && <ErrorNotice message={data ? `Could not refresh ${symbol}: ${detail.error}` : detail.error} onRetry={() => void detail.refresh()} />}
      {!isIndex && !data && !detail.error && <Empty role="status">Loading {symbol}…</Empty>}

      {data && (
        <>
          <Now data={data} board={board} />
          <div className="cols">
            <StockChart data={data} />
            <div className="stack">
              <WhereItStands data={data} company={company} />
              <DeskView symbol={symbol} day={data.source === 'live' ? null : data.source} />
              <WatchToggle symbol={symbol} />
            </div>
          </div>
        </>
      )}

      <section className="panel" aria-label={`More on ${symbol}`}>
        <TabList label={`More on ${symbol}`} className="panel-tabs">
          {tabs.map((id) => (
            <button key={id} type="button" role="tab" aria-selected={tab === id} tabIndex={tab === id ? 0 : -1} onClick={() => router.replace(stockHref(symbol, id), { scroll: false })}>
              {TAB_LABEL[id]}
            </button>
          ))}
        </TabList>
        {tab === 'levels' && (data ? <StockLevels data={data} /> : <Empty>The levels come with the chart, which {detail.error ? 'is not there for this stock' : 'is loading'}.</Empty>)}
        {tab === 'indicators' && <StockIndicators symbol={symbol} />}
        {tab === 'options' && <StockOptions symbol={symbol} />}
        {tab === 'results' && <StockResults symbol={symbol} />}
      </section>
    </>
  )
}

/** The price and the verdict, before anything else. */
function Now({ data, board }: { data: ScreenerSymbol; board: ScreenerBoard | null }) {
  const live = data.source === 'live'
  const opened = data.bars[0]?.[1]
  const since = opened ? ((data.last_price - opened) / opened) * 100 : null
  const { score, state, direction, reason } = data.score
  const found = board ? findStocks(board, data.symbol).find((s) => s.symbol === data.symbol) : undefined
  return (
    <Stats label={`${data.symbol} now`}>
      <Stat lead label={live ? `Last price, live at ${formatIstTime(data.as_of)}` : `Last price, ${formatDay(data.source)}, not live`}>{rupees(data.last_price, 2)}</Stat>
      <Stat label="Since the open" tone={tone(since)}>{change(since)}</Stat>
      <Stat label="Direction" tone={direction > 0 ? 'up' : direction < 0 ? 'down' : ''}>{direction > 0 ? '▲ Bullish' : direction < 0 ? '▼ Bearish' : 'No clear direction'}</Stat>
      <Stat label={score === null || state !== 'scored' ? `Strength: ${reason}` : 'Strength, out of 100'}>{formatScore(score)}</Stat>
      {found && found.where !== 'off' && <Stat label={found.where === 'bullish' ? 'On the bullish board' : 'On the bearish board'}>Rank {found.rank}</Stat>}
    </Stats>
  )
}

function Step({ symbol, label, back }: { symbol: string | null; label: string; back?: boolean }) {
  const Icon = back ? ChevronLeft : ChevronRight
  if (!symbol) return <span className="icon-btn" aria-hidden="true" data-off><Icon /></span>
  return <Link className="icon-btn" href={stockHref(symbol)} aria-label={`${label}: ${symbol}`} title={`${label}: ${symbol}`}><Icon aria-hidden="true" /></Link>
}

function ChooseStock({ board, refused, tab, indices }: { board: ScreenerBoard | null; refused: string; tab: StockTab; indices: string[] }) {
  const sides = [
    { title: 'Strongest, rising', rows: board?.bullish.slice(0, 6) ?? [], tone: 'up' },
    { title: 'Strongest, falling', rows: board?.bearish.slice(0, 6) ?? [], tone: 'down' },
  ].filter((side) => side.rows.length > 0)
  return (
    <Panel title="Choose a stock" note="Type a name or a symbol above, or pick one from the boards.">
      {refused && <p role="alert" className="note warn">“{refused}” is not a stock symbol. Symbols are letters, digits, &amp;, - and _.</p>}
      <div className="choose" role="group" aria-label="On the boards now">
        {sides.map((side) => (
          <div key={side.title}>
            <h3>{side.title}</h3>
            <ul>
              {side.rows.map((row) => (
                <li key={row.symbol}>
                  <Link href={stockHref(row.symbol, tab)}>{row.symbol}</Link>
                  <b className={side.tone}>{formatScore(row.score)}</b>
                </li>
              ))}
            </ul>
          </div>
        ))}
        {indices.length > 0 && (
          <div>
            <h3>Indices</h3>
            <ul>
              {indices.map((symbol) => (
                <li key={symbol}><Link href={stockHref(symbol, 'options')}>{symbol}</Link></li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Panel>
  )
}
