'use client'

import { Suspense, useEffect, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { CalendarRange, Download, RefreshCw, Sparkles } from 'lucide-react'
import { PageHeader } from '@/components/ui/page-header'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Markdown } from '@/components/ui/markdown'
import { type InvestorReport, generateInvestorReport, getInvestorReport, listInvestorReports } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { downloadText } from '@/lib/download'
import { messageOf } from '@/lib/errors'
import { type Cadence, defaultPeriod, periodProblem, reportsFor } from '@/lib/investor-report-period'
import { reportFilename } from '@/lib/markdown'
import { can } from '@/lib/permissions'
import { indiaStamp } from '@/lib/time'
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
      setGenerated(`Generated the ${report.cadence} report for ${report.period_start} to ${report.period_end}.`)
    } catch (err) {
      setGenerateError(messageOf(err, 'Failed to generate report'))
    } finally {
      setGenerating(false)
    }
  }

  const input = 'rounded-lg border border-line bg-page px-2 py-1.5 text-sm text-ink'

  return (
    <>
      <div className="mx-auto flex w-full max-w-[1700px] flex-col gap-5">
        <PageHeader title="Reports">A written report on each week or month of trading, from the trades themselves. One is made every Monday; a period with no trade says so.</PageHeader>

        {reports.error && <ErrorNotice message={`Could not load the reports: ${reports.error}`} onRetry={() => void reports.refresh()} />}

        {canGenerate && (
          <form onSubmit={handleGenerate} className="flex flex-col gap-2 rounded-xl border border-line bg-raised p-3" aria-label="Generate a report" noValidate>
            <div className="flex flex-wrap items-end gap-3">
              <CalendarRange className="size-4 shrink-0 text-accent" />
              <label className="flex flex-col gap-1 text-xs text-ink-2">
                Period start
                <input type="date" value={period.start} max={today} onChange={(e) => changeDate('start', e.target.value)} className={input} />
              </label>
              <label className="flex flex-col gap-1 text-xs text-ink-2">
                Period end
                <input type="date" value={period.end} max={today} onChange={(e) => changeDate('end', e.target.value)} className={input} />
              </label>
              <label className="flex flex-col gap-1 text-xs text-ink-2">
                Cadence
                <select value={cadence} onChange={(e) => changeCadence(e.target.value as Cadence)} className={input}>
                  <option value="weekly">Weekly</option>
                  <option value="monthly">Monthly</option>
                </select>
              </label>
              <button type="submit" disabled={generating || problem !== null} className="button-primary">
                {generating ? <RefreshCw className="size-3 animate-spin" /> : <Sparkles className="size-3" />}Generate now
              </button>
            </div>
            {problem && <p role="alert" className="text-xs text-down">{problem}</p>}
            {existing.length > 0 && (
              <p className="text-xs text-warn">
                A {cadence} report for this period already exists (generated {indiaStamp(existing[0].generated_at)} India time). Generating again writes a second one, which is worth doing only if more has been filled since.
              </p>
            )}
            {generateError && <ErrorNotice message={generateError} />}
            {generated && <p role="status" className="text-xs text-up">{generated}</p>}
          </form>
        )}

        <div className="grid grid-cols-1 gap-5 xl:grid-cols-[320px_1fr]">
          <section className="pulse-panel flex flex-col overflow-hidden">
            <div className="border-b border-line p-4">
              <h2 className="text-base font-semibold">{history.length === 1 ? '1 report' : `${history.length} reports`}</h2>
            </div>
            <div className="flex max-h-[70vh] flex-col overflow-y-auto p-2">
              {reports.loading && !reports.error && <p className="p-3 text-xs text-ink-2">Loading the reports…</p>}
              {!reports.loading && !reports.error && history.length === 0 && <p className="p-3 text-xs text-ink-2">No investor reports yet. The scheduler generates one on its own schedule (see the schedule in System){canGenerate ? ', or use the form above to generate one now.' : '.'}</p>}
              {history.map((r) => (
                <button
                  key={r.id}
                  onClick={() => setChosen(r.id)}
                  aria-current={selectedId === r.id ? 'true' : undefined}
                  className={`flex flex-col gap-1 rounded-lg px-3 py-2.5 text-left text-xs transition-colors ${selectedId === r.id ? 'bg-accent/10 text-accent' : 'text-ink-2 hover:bg-raised'}`}
                >
                  <strong className="text-ink">{r.period_start} → {r.period_end}</strong>
                  <span className="text-xs">{r.cadence} · generated {indiaStamp(r.generated_at)}</span>
                </button>
              ))}
            </div>
          </section>

          <section className="pulse-panel overflow-hidden" aria-label="Report narrative">
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line p-4">
              <div>
                <h2 className="text-base font-semibold">The report</h2>
                {selected && <p className="mt-1 text-xs text-ink-2">{selected.period_start} → {selected.period_end} · {selected.cadence} · generated {indiaStamp(selected.generated_at)} India time by {selected.generated_by}</p>}
              </div>
              {selected && (
                <button type="button" className="button-secondary" onClick={() => downloadText(reportFilename(selected), selected.content_markdown, 'text/markdown;charset=utf-8')}>
                  <Download className="size-3" />Download Markdown
                </button>
              )}
            </div>
            <div className="p-5">
              {detail.error && selectedId && !selected && <ErrorNotice message={`Could not open that report: ${detail.error}`} onRetry={() => void detail.refresh()} />}
              {!selectedId && !reports.loading && <p className="text-xs text-ink-2">{reports.error ? 'The reports could not be loaded, so none can be opened.' : `Select a report from the list${canGenerate ? ', or generate one above' : ''}.`}</p>}
              {selectedId && !selected && !detail.error && <p className="text-xs text-ink-2">Loading…</p>}
              {selected && (
                <>
                  <Markdown source={selected.content_markdown} />
                  <details className="mt-6 text-xs text-ink-2">
                    <summary className="cursor-pointer">The report as written (Markdown)</summary>
                    <pre className="mt-2 overflow-x-auto whitespace-pre-wrap rounded-lg border border-line bg-page p-3 font-mono text-xs leading-relaxed">{selected.content_markdown}</pre>
                  </details>
                </>
              )}
            </div>
          </section>
        </div>
      </div>
    </>
  )
}

export default function InvestorReportsPage() {
  return (
    <Suspense fallback={<div className="mx-auto w-full max-w-[1700px] p-8 text-sm text-ink-2">Loading reports…</div>}>
      <InvestorReports />
    </Suspense>
  )
}
