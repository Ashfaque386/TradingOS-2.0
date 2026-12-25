'use client'

import Link from 'next/link'
import { ExternalLink } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats } from '@/components/ui/figures'
import { Empty } from '@/components/ui/panel'
import { getCompanyFundamentals, getFundamentalsCoverage } from '@/lib/api'
import { crore, fetchSummary, quarterName, revenueLabel, rupees } from '@/lib/company-data'
import { dayShort } from '@/lib/format'
import { stockHref } from '@/lib/stock-view'
import { useQuery } from '@/lib/use-query'

// Each share's reported quarters, read from its integrated filing on NSE, and the valuation worked out
// from them and the data lake's close. Nothing here is estimated: a figure the filing does not carry says
// so, and a valuation that cannot be worked out says why.
export function StockResults({ symbol }: { symbol: string }) {
  const coverage = useQuery('fundamentals-coverage', getFundamentalsCoverage)
  const company = useQuery(`fundamentals:${symbol}`, () => getCompanyFundamentals(symbol))
  const detail = company.data?.symbol === symbol ? company.data : null
  const quarters = detail?.quarters ?? []
  const valuation = detail?.valuation ?? null
  const others = coverage.data?.symbols.filter((s) => s.quarters > 0 && s.symbol !== symbol) ?? []

  return (
    <div className="results" data-testid="fundamentals">
      {company.error && <ErrorNotice message={`Could not load the results: ${company.error}`} onRetry={() => void company.refresh()} />}
      {!detail && !company.error && <Empty role="status">Loading…</Empty>}

      {detail && valuation?.pe !== null && valuation && (
        <section aria-label={`${symbol} valuation`} data-testid="valuation">
          <Stats label="Valuation">
            <Stat label="Price to earnings (P/E)">{valuation.pe}</Stat>
            <Stat label="Earnings yield">{valuation.earnings_yield_pct}%</Stat>
            <Stat label="Earnings a share, last four quarters">{rupees(valuation.trailing_eps)}</Stat>
            <Stat label={`Close on ${dayShort(valuation.close_date)}`}>{rupees(valuation.close)}</Stat>
          </Stats>
          {valuation.note && <p className="note" data-testid="valuation-note">Note: {valuation.note}.</p>}
        </section>
      )}

      {detail && quarters.length === 0 && <Empty>No results are held for {symbol}. They are fetched for the shares the desk traded in the last 30 days.</Empty>}
      {detail && quarters.length > 0 && (
        <section aria-label={`${symbol} quarterly results`}>
          {valuation && valuation.pe === null && <p className="note">No P/E: {valuation.gap ?? 'nothing to work it out from'}.</p>}
          <div className="table-wrap" role="region" aria-label="Quarterly results, scrolls sideways" tabIndex={0}>
            <table className="data-table" aria-label={`${symbol} quarterly results`}>
              <thead>
                <tr><th scope="col">Quarter</th><th scope="col" className="num">Revenue</th><th scope="col" className="num">Net profit</th><th scope="col" className="num">Earnings a share</th><th scope="col">Basis</th><th scope="col">Filing</th></tr>
              </thead>
              <tbody>
                {quarters.map((q) => (
                  <tr key={q.period_end}>
                    <th scope="row">{quarterName(q.period_start, q.period_end)}</th>
                    <td className="num" title={revenueLabel(q)}>{crore(q.revenue)}{q.revenue_basis === 'total_income' ? ' *' : ''}</td>
                    <td className="num">{crore(q.net_profit)}</td>
                    <td className="num">{q.eps_basic === null ? 'Not filed' : rupees(q.eps_basic)}</td>
                    <td>{q.consolidated ? 'Consolidated' : 'Standalone'}{q.audited === false ? ', unaudited' : q.audited ? ', audited' : ''}</td>
                    <td><a className="out-link" href={q.filing_url} target="_blank" rel="noreferrer noopener">XBRL <ExternalLink aria-hidden="true" /></a></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {quarters.some((q) => q.revenue_basis === 'total_income') && <p className="note">* Total income: a bank’s results format has no revenue-from-operations line.</p>}
        </section>
      )}

      {coverage.error && <ErrorNotice message={`Could not load the results held: ${coverage.error}`} onRetry={() => void coverage.refresh()} />}
      {coverage.data && (
        <p className="note" data-testid="fundamentals-fetch">
          {fetchSummary(coverage.data.fetch, 'Company results')} They come from each company’s integrated filing on NSE, weekly.
          {others.length > 0 && <> Also held: {others.slice(0, 12).map((s, i) => <span key={s.symbol}>{i > 0 && ', '}<Link href={stockHref(s.symbol, 'results')}>{s.symbol}</Link></span>)}.</>}
        </p>
      )}
    </div>
  )
}
