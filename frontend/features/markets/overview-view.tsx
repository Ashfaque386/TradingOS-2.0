'use client'

import Link from 'next/link'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Swing } from '@/components/ui/figures'
import { Empty, Panel } from '@/components/ui/panel'
import { type ScreenerOverview, getScreenerOverview } from '@/lib/api'
import { STATE_LABEL, type ScreenerNotice, formatDay, formatIstTime, formatRatio, stateTone } from '@/lib/screener-board'
import { breadthShares, moveText, scatterLayout, sectorLines } from '@/lib/screener-overview'
import { stockHref } from '@/lib/stock-view'
import { useWidth } from '@/lib/use-width'
import { MarketPulseFigures } from './market-pulse'
import { ScreenerNow } from './screener-parts'
import { useScreenerFeed } from './use-screener-feed'

export function OverviewView() {
  const feed = useScreenerFeed('screener:overview', getScreenerOverview)
  const data = feed.data
  return (
    <>
      {!data && feed.error && <ErrorNotice message={`The overview could not be loaded: ${feed.error}`} onRetry={() => void feed.refresh()} />}
      {!data && !feed.error && <Empty role="status">Loading the overview…</Empty>}
      {data && (
        <>
          <ScreenerNow status={data.status} asOf={data.as_of} channel={feed.channel} notices={noticesFor(data)} />
          {feed.error && <ErrorNotice message={`The overview could not be refreshed (${feed.error}).`} onRetry={() => void feed.refresh()} />}
          {data.as_of && (
            <>
              <Breadth data={data} />
              <Scatter data={data} />
              <Sectors data={data} />
            </>
          )}
        </>
      )}
      <MarketPulseFigures />
    </>
  )
}

function noticesFor(data: ScreenerOverview): ScreenerNotice[] {
  const notices: ScreenerNotice[] = []
  if (data.status.state !== 'running') {
    notices.push({ id: `state-${data.status.state}`, tone: stateTone(data.status.state), title: STATE_LABEL[data.status.state], body: data.status.detail })
  }
  if (data.as_of && !data.live) {
    notices.push({ id: 'not-live', tone: 'info', title: `From ${formatDay(data.day)} at ${formatIstTime(data.as_of)}`, body: 'Not live: the last overview written. Nothing newer has been computed.' })
  }
  if (!data.as_of) {
    notices.push({ id: 'nothing', tone: 'info', title: 'Nothing screened yet', body: 'The overview fills in with the first board of a session. No stock is plotted until then.' })
  }
  return notices
}

function Breadth({ data }: { data: ScreenerOverview }) {
  const shares = breadthShares(data.breadth)
  const { advancers, decliners, unchanged } = data.breadth
  return (
    <Panel title="Breadth" note="How many stocks are above, below and at their previous close.">
      <dl className="breadth-figures">
        <div><dt>Advancing</dt><dd className="up">▲ {advancers}{shares && <small>{shares.advancers}%</small>}</dd></div>
        <div><dt>Unchanged</dt><dd>{unchanged}{shares && <small>{shares.unchanged}%</small>}</dd></div>
        <div><dt>Declining</dt><dd className="down">▼ {decliners}{shares && <small>{shares.decliners}%</small>}</dd></div>
      </dl>
      {shares && (
        <div className="breadth-bar" aria-hidden="true">
          <i className="up" style={{ flexGrow: advancers }} />
          <i style={{ flexGrow: unchanged }} />
          <i className="down" style={{ flexGrow: decliners }} />
        </div>
      )}
    </Panel>
  )
}

function Scatter({ data }: { data: ScreenerOverview }) {
  const [box, width] = useWidth<HTMLDivElement>(900)
  const height = width < 600 ? 320 : 520
  const layout = scatterLayout(data.points, width, height, width < 600 ? 2 : 4)
  const strong = [...layout.dots].sort((a, b) => Math.abs(b.cy - layout.zero.y) - Math.abs(a.cy - layout.zero.y) || Math.abs(b.cx - layout.zero.x) - Math.abs(a.cx - layout.zero.x)).slice(0, 9)
  const missing = layout.notPlotted.length

  return (
    <Panel
      title="Every stock: move and strength"
      note="Across is the day’s move, in average daily ranges (ATRs). Up is strength: rising stocks above the line, falling ones below. A bigger dot trades more than usual."
    >
      <div className="scatter">
        <div ref={box}>
          <svg
            className="market-svg"
            viewBox={`0 0 ${width} ${height}`}
            width={width}
            height={height}
            role="img"
            aria-label={`${layout.dots.length} stocks plotted by their move and strength; ${missing} without a move or a score are not plotted. The strongest are listed beside the chart.`}
          >
            {layout.yTicks.map((t) => (
              <g key={`y${t.label}`}>
                <line className={t.label === '0' ? 'axis-zero' : 'grid'} x1={layout.plot.left} x2={layout.plot.right} y1={t.y} y2={t.y} />
                <text x={layout.plot.left - 6} y={t.y + 4} textAnchor="end">{t.label}</text>
              </g>
            ))}
            {layout.xTicks.map((t) => (
              <g key={`x${t.label}`}>
                <line className={t.label === '0' ? 'axis-zero' : 'grid'} x1={t.x} x2={t.x} y1={layout.plot.top} y2={layout.plot.bottom} />
                <text x={t.x} y={layout.plot.bottom + 15} textAnchor="middle">{t.label}</text>
              </g>
            ))}
            {layout.dots.map((dot) => (
              // Not links: 200-odd tab stops would bury the page. The list beside it links the strongest.
              <g key={dot.symbol}>
                <circle className={`dot-${dot.tone}`} cx={dot.cx} cy={dot.cy} r={dot.r} opacity={0.85}>
                  <title>{dot.text}</title>
                </circle>
                {dot.labelled && (
                  <text className="dot-label" x={dot.labelSide === 'right' ? dot.cx + dot.r + 3 : dot.cx - dot.r - 3} y={dot.cy + 4} textAnchor={dot.labelSide === 'right' ? 'start' : 'end'}>
                    {dot.symbol}
                  </text>
                )}
              </g>
            ))}
          </svg>
          {missing > 0 && <p className="note">Not plotted (no move or no score yet): {missing} {missing === 1 ? 'stock' : 'stocks'}.</p>}
        </div>
        {strong.length > 0 && (
          <div>
            <h3>Furthest from the middle</h3>
            <ul className="stand-list">
              {strong.map((dot) => (
                <li key={dot.symbol}>
                  <Link href={stockHref(dot.symbol)}>{dot.symbol}</Link>
                  <span>{dot.text.slice(dot.symbol.length + 2)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Panel>
  )
}

function Sectors({ data }: { data: ScreenerOverview }) {
  const lines = sectorLines(data.sectors, data.leading, data.lagging)
  const widest = Math.max(0.01, ...lines.map((l) => Math.abs(l.median_move ?? 0)))
  return (
    <Panel title="Sectors" note="By the median move of their stocks, so one outlier cannot carry a sector. Fewer than 3 stocks with data shows n/a.">
      {lines.length === 0 ? (
        <Empty>No sector mapping is loaded (Settings &gt; F&amp;O universe).</Empty>
      ) : (
        <div className="table-wrap" role="region" aria-label="Sectors table, scrolls sideways" tabIndex={0}>
          <table className="data-table sector-table">
            <thead>
              <tr>
                <th scope="col">Sector</th>
                <th scope="col" className="wide-only"><span className="sr-only">The median move, drawn</span></th>
                <th scope="col" className="num">Median move</th>
                <th scope="col" className="num">Advancing</th>
                <th scope="col" className="num">Mean strength</th>
                <th scope="col" className="num">Stocks</th>
              </tr>
            </thead>
            <tbody>
              {lines.map((row) => (
                <tr key={row.sector}>
                  <th scope="row">
                    {row.sector}
                    {row.standing && <span className={`tag tag-small ${row.standing === 'leading' ? 'tag-up' : 'tag-down'}`}>{row.standing === 'leading' ? '▲ Leading' : '▼ Lagging'}</span>}
                  </th>
                  <td className="wide-only" aria-hidden="true"><Swing value={row.median_move} widest={widest} /></td>
                  <td className="num">{row.median_move === null ? 'n/a' : moveText(row.median_move)}</td>
                  <td className="num">{row.advancers_share === null ? 'n/a' : `${Math.round(row.advancers_share * 100)}%`}</td>
                  <td className="num">{row.mean_strength === null ? 'n/a' : formatRatio(row.mean_strength, 0)}</td>
                  <td className="num">{row.members}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  )
}
