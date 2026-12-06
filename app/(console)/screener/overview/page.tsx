'use client'

import Link from 'next/link'
import { useEffect, useId, useRef, useState } from 'react'
import { ScreenerNotices, ScreenerStatusLine } from '@/components/screener/screener-parts'
import { useScreenerFeed } from '@/components/screener/use-screener-feed'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type ScreenerOverview, getScreenerOverview } from '@/lib/api'
import { STATE_LABEL, type ScreenerNotice, formatDay, formatIstTime, formatRatio, stateTone } from '@/lib/screener-board'
import { breadthShares, moveText, scatterLayout, sectorLines } from '@/lib/screener-overview'

export default function MarketOverviewPage() {
  const feed = useScreenerFeed('screener:overview', getScreenerOverview)
  const data = feed.data

  if (!data) {
    return feed.error ? (
      <ErrorNotice message={`The overview could not be loaded: ${feed.error}`} onRetry={() => void feed.refresh()} />
    ) : (
      <p role="status" className="screener-muted text-sm">Loading the overview…</p>
    )
  }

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

  return (
    <>
      <ScreenerStatusLine status={data.status} asOf={data.as_of} checkedAt={feed.lastUpdated} channel={feed.channel} />
      {feed.error && <ErrorNotice message={`The overview could not be refreshed (${feed.error}).`} onRetry={() => void feed.refresh()} />}
      <ScreenerNotices notices={notices} />
      {data.as_of && (
        <>
          <Breadth data={data} />
          <Scatter data={data} />
          <Sectors data={data} />
        </>
      )}
    </>
  )
}

function Breadth({ data }: { data: ScreenerOverview }) {
  const headingId = useId()
  const shares = breadthShares(data.breadth)
  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>Breadth</h2>
      <p>Stocks above, below and at their previous close.</p>
      <dl className="screener-facts">
        <div><dt>Advancing</dt><dd className="text-bull">▲ {data.breadth.advancers}{shares && <span className="screener-muted text-xs font-normal"> ({shares.advancers}%)</span>}</dd></div>
        <div><dt>Declining</dt><dd className="text-bear">▼ {data.breadth.decliners}{shares && <span className="screener-muted text-xs font-normal"> ({shares.decliners}%)</span>}</dd></div>
        <div><dt>Unchanged</dt><dd>{data.breadth.unchanged}{shares && <span className="screener-muted text-xs font-normal"> ({shares.unchanged}%)</span>}</dd></div>
      </dl>
      {shares && (
        <div className="screener-breadth" aria-hidden="true">
          <span data-side="up" style={{ width: `${shares.advancers}%` }} />
          <span data-side="flat" style={{ width: `${shares.unchanged}%` }} />
          <span data-side="down" style={{ width: `${shares.decliners}%` }} />
        </div>
      )}
    </section>
  )
}

function Scatter({ data }: { data: ScreenerOverview }) {
  const headingId = useId()
  const boxRef = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(900)
  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const measure = () => setWidth(Math.max(280, Math.round(el.getBoundingClientRect().width)))
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])
  const height = width < 600 ? 320 : 440
  const layout = scatterLayout(data.points, width, height, width < 600 ? 2 : 4)
  const strong = [...layout.dots].sort((a, b) => Math.abs(b.cy - layout.zero.y) - Math.abs(a.cy - layout.zero.y)).slice(0, 10)

  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>Every stock: move and strength</h2>
      <p>
        Across: the day&apos;s move in daily ATRs. Up: the signed strength (bullish above the line, bearish below, −100 to +100).
        A bigger dot has higher relative volume.
      </p>
      <div ref={boxRef} className="mt-3">
        <svg
          className="screener-svg"
          viewBox={`0 0 ${width} ${height}`}
          width={width}
          height={height}
          role="img"
          aria-label={`${layout.dots.length} stocks plotted by their move and strength; ${layout.notPlotted.length} without a move or a score are not plotted. The strongest are listed below the chart.`}
        >
          {layout.yTicks.map((t) => (
            <g key={`y${t.label}`}>
              <line className={t.label === '0' ? 'axis-zero' : 'grid'} x1={layout.plot.left} x2={layout.plot.right} y1={t.y} y2={t.y} />
              <text x={layout.plot.left - 6} y={t.y + 3} textAnchor="end">{t.label}</text>
            </g>
          ))}
          {layout.xTicks.map((t) => (
            <g key={`x${t.label}`}>
              <line className={t.label === '0' ? 'axis-zero' : 'grid'} x1={t.x} x2={t.x} y1={layout.plot.top} y2={layout.plot.bottom} />
              <text x={t.x} y={layout.plot.bottom + 14} textAnchor="middle">{t.label}</text>
            </g>
          ))}
          <text x={(layout.plot.left + layout.plot.right) / 2} y={height - 4} textAnchor="middle">Move (daily ATRs)</text>
          {layout.dots.map((dot) => (
            // Not links: 200-odd tab stops would bury the page. The list below links the strongest.
            <g key={dot.symbol}>
              <circle className={`dot-${dot.tone}`} cx={dot.cx} cy={dot.cy} r={dot.r} opacity={0.85}>
                <title>{dot.text}</title>
              </circle>
              {dot.labelled && (
                <text
                  className="dot-label"
                  x={dot.labelSide === 'right' ? dot.cx + dot.r + 3 : dot.cx - dot.r - 3}
                  y={dot.cy + 3}
                  textAnchor={dot.labelSide === 'right' ? 'start' : 'end'}
                >
                  {dot.symbol}
                </text>
              )}
            </g>
          ))}
        </svg>
      </div>
      {layout.notPlotted.length > 0 && (
        <p className="screener-muted mt-2 text-xs">
          Not plotted (no move or no score yet): {layout.notPlotted.length} {layout.notPlotted.length === 1 ? 'stock' : 'stocks'}.
        </p>
      )}
      {strong.length > 0 && (
        <>
          <h3 className="mt-3 text-sm font-semibold text-foreground">Furthest from the middle</h3>
          <ul className="screener-results">
            {strong.map((dot) => (
              <li key={dot.symbol}>
                <Link href={`/screener/chart?symbol=${encodeURIComponent(dot.symbol)}`}>{dot.symbol}</Link>
                <span>{dot.text.slice(dot.symbol.length + 2)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}

function Sectors({ data }: { data: ScreenerOverview }) {
  const headingId = useId()
  const lines = sectorLines(data.sectors, data.leading, data.lagging)
  return (
    <section className="screener-card" aria-labelledby={headingId}>
      <h2 id={headingId}>Sectors</h2>
      <p>
        By the median move of their stocks, so one outlier cannot carry a sector.
        {data.leading.length > 0 && ` Leading: ${data.leading.join(', ')}.`}
        {data.lagging.length > 0 && ` Lagging: ${data.lagging.join(', ')}.`}
        {' '}A sector with fewer than 3 stocks with data shows n/a.
      </p>
      {lines.length === 0 ? (
        <p className="screener-muted mt-3 text-xs">No sector mapping is loaded (Settings &gt; F&amp;O universe).</p>
      ) : (
        <div className="screener-scroll" role="region" aria-label="Sectors table, scrolls sideways" tabIndex={0}>
          <table className="screener-table">
            <thead>
              <tr>
                <th scope="col">Sector</th>
                <th scope="col">Standing</th>
                <th scope="col" className="num">Stocks</th>
                <th scope="col" className="num">Median move</th>
                <th scope="col" className="num">Advancing</th>
                <th scope="col" className="num">Mean strength</th>
              </tr>
            </thead>
            <tbody>
              {lines.map((row) => (
                <tr key={row.sector}>
                  <td>{row.sector}</td>
                  <td className={row.standing === 'leading' ? 'text-bull' : row.standing === 'lagging' ? 'text-bear' : 'screener-muted'}>
                    {row.standing === 'leading' ? '▲ Leading' : row.standing === 'lagging' ? '▼ Lagging' : '–'}
                  </td>
                  <td className="num">{row.members}</td>
                  <td className="num">{row.median_move === null ? 'n/a' : moveText(row.median_move)}</td>
                  <td className="num">{row.advancers_share === null ? 'n/a' : `${Math.round(row.advancers_share * 100)}%`}</td>
                  <td className="num">{row.mean_strength === null ? 'n/a' : formatRatio(row.mean_strength, 0)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
