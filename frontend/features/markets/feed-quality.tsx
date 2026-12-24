'use client'

import { useId } from 'react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { getScreenerFeedQuality } from '@/lib/api'
import { feedCheckRow, feedSummaries } from '@/lib/screener-feed-quality'
import { useQuery } from '@/lib/use-query'

// How close the bars built during each kept session came to the official candles (bar_check), per
// session and per feed. Read once when the page opens: a new session is kept once a day, after the close.
export function FeedQuality() {
  const headingId = useId()
  const query = useQuery('screener:feed-quality', getScreenerFeedQuality)
  const sessions = query.data?.sessions ?? []
  const rows = sessions.map(feedCheckRow)
  const summaries = feedSummaries(sessions)

  return (
    <section className="screener-card" aria-labelledby={headingId} data-testid="feed-quality">
      <h2 id={headingId}>Feed quality</h2>
      <p>
        After each close the bars built during the session are compared with the broker&apos;s official minute candles
        (section 1, &ldquo;How close the bars came&rdquo;): the share of minutes whose high and low were caught exactly,
        and by how much the official high was above, or the low below, as a percent of the price. It measures the feed
        and changes no score.
      </p>
      {query.error && !query.data && (
        <ErrorNotice message={`Feed quality could not be loaded: ${query.error}`} onRetry={() => void query.refresh()} />
      )}
      {!query.data && !query.error && <p role="status" className="screener-muted mt-3 text-xs">Loading…</p>}
      {query.data && rows.length === 0 && (
        <p className="screener-muted mt-3 text-xs">No session has been kept yet. The first check is written after the first close.</p>
      )}
      {summaries.length > 0 && (
        <div className="screener-scroll mt-3" role="region" aria-label="Feed quality by feed, scrolls sideways" tabIndex={0}>
          <table className="screener-table">
            <caption className="sr-only">Feed quality by feed, weighted by the minutes compared</caption>
            <thead>
              <tr>
                <th scope="col">Feed</th>
                <th scope="col" className="num">Sessions</th>
                <th scope="col" className="num">Minutes</th>
                <th scope="col" className="num">High exact</th>
                <th scope="col" className="num">Low exact</th>
                <th scope="col" className="num">Mean gap (high / low)</th>
              </tr>
            </thead>
            <tbody>
              {summaries.map((s) => (
                <tr key={s.kind}>
                  <th scope="row">{s.feed}</th>
                  <td className="num">{s.sessions}</td>
                  <td className="num">{s.minutes.toLocaleString('en-IN')}</td>
                  <td className="num">{s.highExact}</td>
                  <td className="num">{s.lowExact}</td>
                  <td className="num">{s.meanGap}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {rows.length > 0 && (
        <div className="screener-scroll mt-3" role="region" aria-label="Feed quality by session, scrolls sideways" tabIndex={0}>
          <table className="screener-table">
            <caption className="sr-only">Feed quality of each kept session, newest first</caption>
            <thead>
              <tr>
                <th scope="col">Session</th>
                <th scope="col">Feed</th>
                <th scope="col">Samples</th>
                <th scope="col" className="num">Minutes</th>
                <th scope="col" className="num">High exact</th>
                <th scope="col" className="num">Low exact</th>
                <th scope="col" className="num">Mean gap</th>
                <th scope="col" className="num">Largest gap</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.day}>
                  <th scope="row">{row.label}</th>
                  {row.note ? (
                    <>
                      <td>{row.feed}</td>
                      <td>{row.samples}</td>
                      <td colSpan={5} className="screener-muted">{row.note}</td>
                    </>
                  ) : (
                    <>
                      <td>{row.feed}</td>
                      <td>{row.samples}</td>
                      <td className="num">{row.minutes.toLocaleString('en-IN')}</td>
                      <td className="num">{row.highExact}</td>
                      <td className="num">{row.lowExact}</td>
                      <td className="num">{row.meanGap}</td>
                      <td className="num">{row.maxGap}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
