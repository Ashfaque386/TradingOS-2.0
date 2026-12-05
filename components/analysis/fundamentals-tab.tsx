'use client'

import { useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { ErrorNotice } from '@/components/ui/error-notice'
import { getCompanyFundamentals, getFundamentalsCoverage } from '@/lib/api'
import { crore, fetchSummary, quarterName, revenueLabel, rupees } from '@/lib/company-data'
import { useQuery } from '@/lib/use-query'

// Gap G28: each subscribed share's reported quarters, read from its integrated filing on NSE, and the
// valuation worked out from them and the data lake's close. Nothing here is estimated: a figure the
// filing does not carry says so, and a valuation that cannot be worked out says why.

export function FundamentalsTab() {
  const coverage = useQuery('fundamentals-coverage', getFundamentalsCoverage)
  const [symbol, setSymbol] = useState<string | null>(null)
  const [draft, setDraft] = useState('')

  const first = coverage.data?.symbols.find((s) => s.quarters > 0)?.symbol ?? null
  const shown = symbol ?? first
  const company = useQuery(`fundamentals:${shown ?? ''}`, () => getCompanyFundamentals(shown ?? ''), { enabled: shown !== null })
  const detail = company.data
  const error = company.error

  const quarters = detail?.symbol === shown ? detail.quarters : []
  const valuation = detail?.symbol === shown ? detail.valuation : null

  return (
    <div className="space-y-5" data-testid="fundamentals-tab">
      {coverage.error && <ErrorNotice message={`Could not load the results held: ${coverage.error}`} onRetry={() => void coverage.refresh()} />}
      {coverage.data && (
        <section aria-label="Shares with results">
          <p className="set-inbound-note mb-2" data-testid="fundamentals-fetch">
            {fetchSummary(coverage.data.fetch, 'Company results')} Results come from each company&apos;s integrated filing on NSE, for the shares
            with a paper or live subscription, weekly.
          </p>
          {coverage.data.symbols.length === 0 ? (
            <p className="text-xs text-muted-foreground">No share has a subscription yet, so no results are fetched.</p>
          ) : (
            <div className="flex flex-wrap gap-2" role="group" aria-label="Choose a share">
              {coverage.data.symbols.map((s) => (
                <button
                  key={s.symbol}
                  className={`set-btn ${s.symbol === shown ? 'set-btn-primary' : 'set-btn-ghost'}`}
                  aria-pressed={s.symbol === shown}
                  onClick={() => setSymbol(s.symbol)}
                >
                  {s.symbol} <small className="ml-1 opacity-70">{s.quarters === 0 ? 'none yet' : `${s.quarters} qtr`}</small>
                </button>
              ))}
            </div>
          )}
          <form
            className="mt-3 flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              if (draft.trim()) setSymbol(draft.trim().toUpperCase())
            }}
          >
            <label className="set-field">
              Another symbol
              <input value={draft} maxLength={32} onChange={(e) => setDraft(e.target.value)} placeholder="INFY" />
            </label>
            <button className="set-btn set-btn-ghost" type="submit" disabled={draft.trim() === ''}>Show</button>
          </form>
        </section>
      )}

      {error && <ErrorNotice message={`Could not load the results: ${error}`} onRetry={() => void company.refresh()} />}

      {shown && detail?.symbol === shown && (
        <>
          <section aria-label={`${shown} valuation`} data-testid="valuation">
            <h3 className="mb-1 text-sm font-semibold">{shown}: valuation</h3>
            {valuation && valuation.pe !== null ? (
              <p className="text-xs">
                P/E <strong className="mono">{valuation.pe}</strong> and earnings yield <strong className="mono">{valuation.earnings_yield_pct}%</strong>, from the
                close of {rupees(valuation.close)} on {valuation.close_date} and a trailing EPS of {rupees(valuation.trailing_eps)} (the four quarters
                to {valuation.eps_quarters[0]}).
                {valuation.note && <span className="mt-1 block text-muted-foreground" data-testid="valuation-note">Note: {valuation.note}.</span>}
              </p>
            ) : (
              <p className="text-xs text-muted-foreground">No P/E: {valuation?.gap ?? 'nothing to work it out from'}.</p>
            )}
          </section>

          <section aria-label={`${shown} quarterly results`}>
            <h3 className="mb-1 text-sm font-semibold">{shown}: quarterly results</h3>
            {quarters.length === 0 ? (
              <p className="text-xs text-muted-foreground">No results are held for {shown}. Results are fetched only for shares with a subscription.</p>
            ) : (
              <div className="set-matrix table-scroll">
                <table aria-label={`${shown} quarterly results`}>
                  <thead>
                    <tr><th>Quarter</th><th>Revenue</th><th>Net profit</th><th>Basic EPS</th><th>Basis</th><th>Filing</th></tr>
                  </thead>
                  <tbody>
                    {quarters.map((q) => (
                      <tr key={q.period_end}>
                        <td>{quarterName(q.period_start, q.period_end)}</td>
                        <td className="mono" title={revenueLabel(q)}>{crore(q.revenue)}{q.revenue_basis === 'total_income' ? ' *' : ''}</td>
                        <td className="mono">{crore(q.net_profit)}</td>
                        <td className="mono">{q.eps_basic === null ? 'Not filed' : rupees(q.eps_basic)}</td>
                        <td>{q.consolidated ? 'Consolidated' : 'Standalone'}{q.audited === false ? ', unaudited' : q.audited ? ', audited' : ''}</td>
                        <td>
                          <a className="inline-flex items-center gap-1 underline" href={q.filing_url} target="_blank" rel="noreferrer noopener">
                            XBRL <ExternalLink className="size-3" />
                          </a>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {quarters.some((q) => q.revenue_basis === 'total_income') && (
              <p className="set-inbound-note mt-1">* Total income: a bank&apos;s results format has no revenue-from-operations line.</p>
            )}
          </section>
        </>
      )}
    </div>
  )
}
