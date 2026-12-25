'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Stat, Stats } from '@/components/ui/figures'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { type PipelineStatusEntry, getDatalakeStatus, listProvenance } from '@/lib/api'
import { behindWords, pipelineLabel, plainError, sourceLabel, statusLight } from '@/lib/datalake'
import { dayShort, momentShort } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

const BEHIND_TONE = { ok: 'up', bad: 'down', none: '' } as const
const RUN_WORDS: Record<string, string> = { success: 'Done', partial: 'Partly done', failed: 'Failed' }
const runWords = (status: string) => RUN_WORDS[status] ?? status

/** The downloads: how far the prices held reach, and how each download last went. */
export function DataLake() {
  const { data: lake, error, refresh } = usePolling(
    async () => {
      const [status, runs] = await Promise.all([getDatalakeStatus(), listProvenance()])
      return { status, runs }
    },
    { intervalMs: 30_000 },
  )
  if (!lake) {
    return error ? (
      <ErrorNotice message={`Could not load the data lake status: ${error}`} onRetry={() => void refresh()} />
    ) : (
      <Empty role="status">Loading…</Empty>
    )
  }
  const { status, runs } = lake
  const behind = behindWords(status.daily_data_behind_trading_days)
  return (
    <>
      <Stats label="Prices held">
        <Stat lead label={<span data-testid="lake-behind">Daily prices: {behind.text}</span>} tone={BEHIND_TONE[behind.tone]}>{dayShort(status.most_recent_daily_data_date)}</Stat>
        <Stat label="Backtests need daily prices to">{dayShort(status.required_daily_data_date)}</Stat>
        <Stat label="Stocks with daily prices">{status.symbols_with_daily_data.toLocaleString('en-IN')}</Stat>
        <Stat label="Newest minute prices">{dayShort(status.most_recent_intraday_data_date)}</Stat>
        <Stat label="Stocks with minute prices">{status.symbols_with_intraday_data.toLocaleString('en-IN')}</Stat>
      </Stats>
      <Panel title="Downloads" note={`Each one, including any that has never run. Checked ${momentShort(status.as_of)}.`}>
        <ul className="state-list">
          {status.pipelines.map((p) => <Pipeline key={p.pipeline} pipeline={p} />)}
        </ul>
      </Panel>
      <Panel title="Recent runs" note={runs.length > 0 ? `The latest ${runs.length}, newest first.` : undefined}>
        {runs.length === 0 ? (
          <Empty>No download has run yet.</Empty>
        ) : (
          <ScrollBox label="Recent runs">
            <table className="data-table">
              <thead>
                <tr><th scope="col">Download</th><th scope="col" className="wide-only">Finished</th><th scope="col">Result</th><th scope="col" className="wide-only">From</th><th scope="col" className="num wide-only">Stocks</th><th scope="col" className="num wide-only">Rows</th></tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id}>
                    <th scope="row">{pipelineLabel(r.pipeline)}<small className="cell-note narrow-only">{momentShort(r.completed_at)}</small></th>
                    <td className="when wide-only">{momentShort(r.completed_at)}</td>
                    <td><span className={r.status === 'failed' ? 'down' : r.status === 'partial' ? 'warn' : ''}>{runWords(r.status)}</span>{r.error_message && <small className="cell-note">{plainError(r.error_message)}</small>}</td>
                    <td className="wide-only">{sourceLabel(r.source)}</td>
                    <td className="num wide-only">{r.symbols_processed.toLocaleString('en-IN')}</td>
                    <td className="num wide-only">{r.rows_ingested.toLocaleString('en-IN')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollBox>
        )}
      </Panel>
    </>
  )
}

function Pipeline({ pipeline: p }: { pipeline: PipelineStatusEntry }) {
  return (
    <li data-light={statusLight(p.last_run_status)}>
      <b>{pipelineLabel(p.pipeline)}</b>
      <span>
        {p.last_run_status ? `${runWords(p.last_run_status)}, ${momentShort(p.last_run_at)}` : 'Never run'}
        {p.last_error && <small>{plainError(p.last_error)}</small>}
        {p.last_run_status === 'failed' && p.last_success_at && <small>Last done {momentShort(p.last_success_at)}</small>}
      </span>
    </li>
  )
}
