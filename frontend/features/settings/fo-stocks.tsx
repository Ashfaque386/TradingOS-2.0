'use client'

import { useState } from 'react'
import { Search } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { FoldedPanel, OutcomeLine, StatusPanel, useWork } from '@/features/settings/parts'
import { ValuePanels } from '@/features/settings/value-panels'
import { type FoUniverse, type FoUniverseFileKind, getFoUniverse, refreshFoUniverse, uploadFoUniverseFile } from '@/lib/api'
import {
  LOT_FILE_URL,
  SECTOR_FILE_URL,
  changeSummary,
  crossCheckSummary,
  filterUnderlyings,
  howMany,
  lastChangeWords,
  listSummary,
  lotText,
  sectorSummary,
  sectorText,
} from '@/lib/fo-universe'
import { dayShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

/** Every stock and index with futures and options on NSE: what the Screener ranks and the desk picks from. */
export function FoStocks() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/fo-universe/refresh')
  const { data, error, refresh } = useQuery('fo-universe', getFoUniverse)
  const { busy, outcome, run } = useWork()

  if (!data) return error ? <ErrorNotice message={`Could not load the list: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Loading the list…</Empty>
  const check = crossCheckSummary(data.cross_check)
  const change = data.last_change && lastChangeWords(data.last_change)
  const sectors = sectorSummary(data)

  return (
    <>
      <StatusPanel
        testId="fo-status"
        tone={!data.loaded || data.notice || !check.ok ? 'warn' : 'ok'}
        title={data.loaded ? howMany(data) : 'No list yet'}
        action={canEdit && (
          <button type="button" className="btn" disabled={busy} onClick={() => void run(async () => { const did = await refreshFoUniverse(); await refresh(); return changeSummary(did) }, 'NSE’s list could not be read.')}>
            {busy ? 'Reading…' : 'Refresh now'}
          </button>
        )}
      >
        <p>The Screener and the desk pick only from these.{data.loaded && ` ${listSummary(data)} ${check.text}`}</p>
        {change && <p>The last change was on {dayShort(data.last_change!.at)}: {change}.</p>}
        {data.notice && <p className="set-status-problem" role="alert" data-testid="fo-universe-notice">{data.notice}</p>}
        <OutcomeLine outcome={outcome} testId="fo-refresh-result" />
      </StatusPanel>

      {data.loaded && <List data={data} note={sectors} />}
      {canEdit && <Files onLoaded={refresh} />}
      <ValuePanels page="fo-stocks" />
    </>
  )
}

function List({ data, note }: { data: FoUniverse; note: string | null }) {
  const [text, setText] = useState('')
  const rows = filterUnderlyings(data.underlyings, text)
  return (
    <Panel
      title="The list"
      note={<span aria-live="polite">{text.trim() ? `${rows.length} of ${data.underlyings.length} match.` : `The lot is how many shares one futures contract holds.${note ? ` ${note}` : ''}`}</span>}
      actions={
        <label className="find">
          <Search aria-hidden="true" />
          <input type="search" value={text} onChange={(event) => setText(event.target.value)} placeholder="Name, symbol or sector" aria-label="Find a stock" />
        </label>
      }
    >
      {rows.length === 0 ? (
        <Empty>Nothing matches &ldquo;{text.trim()}&rdquo;.</Empty>
      ) : (
        <ScrollBox label="Stocks and indices with futures and options" tall>
          <table className="data-table" aria-label="F&O stocks and indices">
            <thead><tr><th scope="col">Name</th><th scope="col">Sector</th><th scope="col" className="num">Lot</th></tr></thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.symbol} data-symbol={row.symbol}>
                  <th scope="row">{row.symbol}<span className="cell-note">{row.name}</span></th>
                  <td>{sectorText(row)}</td>
                  <td className="num" title={row.lot_month ? `For ${row.lot_month}` : undefined}>{lotText(row)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollBox>
      )}
    </Panel>
  )
}

const FILES: { kind: FoUniverseFileKind; label: string; what: string; url: string }[] = [
  { kind: 'lots', label: 'Stocks and lot sizes', what: 'fo_mktlots.csv, from NSE', url: LOT_FILE_URL },
  { kind: 'sectors', label: 'Sectors', what: 'the Nifty Total Market list, from NSE Indices', url: SECTOR_FILE_URL },
]

/** For a day NSE's site turns the app away: a person can still open the files in a browser. */
function Files({ onLoaded }: { onLoaded: () => Promise<void> }) {
  const { busy, outcome, run } = useWork()
  return (
    <FoldedPanel title="NSE not answering?" note="Download its files in your browser and load them here.">
      <ul className="set-rows">
        {FILES.map((file) => (
          <li key={file.kind} className="set-row">
            <div className="set-row-text">
              <b>{file.label}</b>
              <p>Download <a className="more-link" href={file.url} target="_blank" rel="noreferrer noopener">{file.what}</a>, then choose it here.</p>
            </div>
            <div className="set-row-control">
              <input
                type="file"
                accept=".csv,text/csv"
                className="set-file"
                aria-label={`Load the file: ${file.label}`}
                disabled={busy}
                onChange={(event) => {
                  const input = event.target
                  const chosen = input.files?.[0]
                  if (!chosen) return
                  void run(async () => {
                    const did = await uploadFoUniverseFile(file.kind, await chosen.text())
                    await onLoaded()
                    return `${chosen.name} is loaded. ${changeSummary(did)}`
                  }, 'The file was not loaded.').then(() => { input.value = '' })
                }}
              />
            </div>
          </li>
        ))}
      </ul>
      <OutcomeLine outcome={outcome} testId="fo-file-result" />
    </FoldedPanel>
  )
}
