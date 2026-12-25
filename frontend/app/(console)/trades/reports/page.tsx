'use client'

import { Suspense, useEffect, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { Download } from 'lucide-react'
import { PageHeader } from '@/components/ui/page-header'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { DeskNotes } from '@/features/trades/desk-notes'
import { Markdown } from '@/components/ui/markdown'
import { type InvestorReport, generateInvestorReport, getInvestorReport, listInvestorReports } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { downloadText } from '@/lib/download'
import { messageOf } from '@/lib/errors'
import { dayShort, momentShort } from '@/lib/format'
import { type Cadence, defaultPeriod, periodProblem, reportsFor } from '@/lib/investor-report-period'
import { reportFilename } from '@/lib/markdown'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

function InvestorReports() {
  const { role } = useAuth()
  // POST /investor-reports/generate is SystemAdministrator/PortfolioManager-only
  // server-side (src/api/routes/investor_reports.py's _OPERATOR_ROLES).
  const canGenerate = can(role, 'POST /api/v1/investor-reports/generate')
  const today = todayInIndia(new Date())

  const reports = useQuery('investor-reports', listInvestorReports)
  const history = reports.data ?? []

  // Which report is open: one chosen here, or one named in the address, else the newest.
  const search = useSearchParams()
  const [chosen, setChosen] = useState<string | null>(() => search.get('report'))
  const selectedId = chosen ?? history[0]?.id ?? null
  const detail = useQuery(`investor-report:${selectedId}`, () => getInvestorReport(selectedId as string), { enabled: selectedId !== null })
  const selected: InvestorReport | null = detail.data?.id === selectedId ? detail.data : null

  useEffect(() => {
    if (chosen) window.history.replaceState(null, '', `${window.location.pathname}?report=${encodeURIComponent(chosen)}`)
  }, [chosen])

  // The form opens on the period the scheduler would report next, and follows the cadence until the dates are edited.
  const [cadence, setCadence] = useState<Cadence>('weekly')
  const [period, setPeriod] = useState(() => defaultPeriod('weekly', today))
  const [edited, setEdited] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [generateError, setGenerateError] = useState<string | null>(null)
  const [generated, setGenerated] = useState<string | null>(null)

  const problem = periodProblem(period.start, period.end, cadence, today)
  const existing = problem ? [] : reportsFor(history, period.start, period.end, cadence)

  const changeCadence = (next: Cadence) => {
    setCadence(next)
    setGenerated(null)
    if (!edited) setPeriod(defaultPeriod(next, today))
  }
  const changeDate = (field: 'start' | 'end', value: string) => {
    setEdited(true)
    setGenerated(null)
    setPeriod((p) => ({ ...p, [field]: value }))
  }

  async function handleGenerate(event: React.FormEvent) {
    event.preventDefault()
    if (problem) return
    setGenerating(true)
    setGenerateError(null)
    setGenerated(null)
    try {
      const report = await generateInvestorReport({ period_start: period.start, period_end: period.end, cadence })
      await reports.refresh()
      setChosen(report.id)
      setGenerated(`Generated the ${report.cadence} report for ${dayShort(report.period_start)} to ${dayShort(report.period_end)}.`)
    } catch (err) {
      setGenerateError(messageOf(err, 'Failed to generate report'))
    } finally {
      setGenerating(false)
    }
  }

  const span = (r: { period_start: string; period_end: string }) => `${dayShort(r.period_start)} to ${dayShort(r.period_end)}`
  const cadenceName = (c: string) => c[0].toUpperCase() + c.slice(1)

  return (
    <div className="view">
      <PageHeader title="Reports">A written report on each week or month of trading, from the trades themselves. One is made every Monday; a period with no trade says so.</PageHeader>

      {reports.error && <ErrorNotice message={`Could not load the reports: ${reports.error}`} onRetry={() => void reports.refresh()} />}

      <div className="reports">
        <div className="stack">
          <Panel title={history.length === 1 ? '1 report' : `${history.length} reports`}>
            {reports.loading && !reports.error && <Empty role="status">Loading the reports…</Empty>}
            {!reports.loading && !reports.error && history.length === 0 && <Empty>No investor reports yet. One is written every Monday{canGenerate ? ', or write one now below.' : '.'}</Empty>}
            {history.length > 0 && (
              <ScrollBox label="Reports">
                <ul className="pick-list">
                  {history.map((r) => (
                    <li key={r.id}>
                      <button type="button" onClick={() => setChosen(r.id)} aria-current={selectedId === r.id ? 'true' : undefined}>
                        <b>{span(r)}</b>
                        <span>{cadenceName(r.cadence)}, written {momentShort(r.generated_at)}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </ScrollBox>
            )}
          </Panel>
          {canGenerate && (
            <Panel title="Write one now" note="For a week or a month of your choice.">
              <form onSubmit={handleGenerate} className="fields" aria-label="Generate a report" noValidate>
                <label>Period start<input className="field-box" type="date" value={period.start} max={today} onChange={(e) => changeDate('start', e.target.value)} /></label>
                <label>Period end<input className="field-box" type="date" value={period.end} max={today} onChange={(e) => changeDate('end', e.target.value)} /></label>
                <label>
                  Cadence
                  <select className="field-box" value={cadence} onChange={(e) => changeCadence(e.target.value as Cadence)}>
                    <option value="weekly">Weekly</option>
                    <option value="monthly">Monthly</option>
                  </select>
                </label>
                <button type="submit" disabled={generating || problem !== null} className="btn btn-primary">{generating ? 'Writing it…' : 'Generate now'}</button>
              </form>
              {problem && <p role="alert" className="note down">{problem}</p>}
              {existing.length > 0 && (
                <p className="note">
                  A {cadence} report for this period already exists (generated {momentShort(existing[0].generated_at)} India time). Generating again writes a second one, which is worth doing only if more has been filled since.
                </p>
              )}
              {generateError && <ErrorNotice message={generateError} />}
              {generated && <p role="status" className="note up">{generated}</p>}
            </Panel>
          )}
        </div>

        <section className="panel" aria-label="Report narrative">
          <header className="panel-head">
            <div>
              <h2>{selected ? span(selected) : 'The report'}</h2>
              {selected && <p>{cadenceName(selected.cadence)}, generated {momentShort(selected.generated_at)} India time by {selected.generated_by}</p>}
            </div>
            {selected && (
              <button type="button" className="btn" onClick={() => downloadText(reportFilename(selected), selected.content_markdown, 'text/markdown;charset=utf-8')}>
                <Download className="size-4" aria-hidden="true" />Download Markdown
              </button>
            )}
          </header>
          {detail.error && selectedId && !selected && <ErrorNotice message={`Could not open that report: ${detail.error}`} onRetry={() => void detail.refresh()} />}
          {!selectedId && !reports.loading && <Empty>{reports.error ? 'The reports could not be loaded, so none can be opened.' : `Pick a report from the list${canGenerate ? ', or write one now' : ''}.`}</Empty>}
          {selectedId && !selected && !detail.error && <Empty role="status">Loading…</Empty>}
          {selected && (
            <>
              <Markdown source={selected.content_markdown} />
              <details className="more">
                <summary>The report as written (Markdown)</summary>
                <pre className="as-written">{selected.content_markdown}</pre>
              </details>
            </>
          )}
        </section>
      </div>

      <DeskNotes />
    </div>
  )
}

export default function InvestorReportsPage() {
  return (
    <Suspense fallback={<Empty role="status">Loading the reports…</Empty>}>
      <InvestorReports />
    </Suspense>
  )
}
