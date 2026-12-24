'use client'

import { useRef, useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { type FoUniverseFileKind, ApiError, getFoUniverse, refreshFoUniverse, uploadFoUniverseFile } from '@/lib/api'
import {
  LOT_FILE_URL,
  SECTOR_FILE_URL,
  changeSummary,
  crossCheckSummary,
  filterUnderlyings,
  listSummary,
  lotText,
  sectorSummary,
  sectorText,
} from '@/lib/fo-universe'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'

// The Screener's universe: every underlying with futures and options on NSE, from NSE's own list,
// each stock's sector from NSE Indices. Nothing is made up: a stock that file does not list is shown
// as unclassified, and an empty universe says so.

const FILES: { kind: FoUniverseFileKind; label: string; hint: string }[] = [
  { kind: 'lots', label: 'Upload fo_mktlots.csv', hint: 'NSE’s list of F&O underlyings and lot sizes' },
  { kind: 'sectors', label: 'Upload sector file', hint: 'NSE Indices’ Nifty Total Market constituents CSV' },
]

export function FoUniverseSection() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/settings/fo-universe/refresh')
  const universe = useQuery('fo-universe', getFoUniverse)
  const data = universe.data
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const [outcome, setOutcome] = useState<{ ok: boolean; text: string } | null>(null)
  const inputs = useRef<Record<FoUniverseFileKind, HTMLInputElement | null>>({ lots: null, sectors: null })

  async function run(action: () => Promise<string>) {
    setBusy(true)
    setOutcome(null)
    try {
      setOutcome({ ok: true, text: await action() })
    } catch (err) {
      setOutcome({ ok: false, text: err instanceof ApiError ? err.message : 'Nothing was changed.' })
    } finally {
      setBusy(false)
      await universe.refresh()
    }
  }

  async function upload(kind: FoUniverseFileKind, file: File) {
    await run(async () => {
      const change = await uploadFoUniverseFile(kind, await file.text())
      return `${file.name} loaded: ${changeSummary(change)}`
    })
    const input = inputs.current[kind]
    if (input) input.value = ''
  }

  const check = data ? crossCheckSummary(data.cross_check) : null
  const rows = data ? filterUnderlyings(data.underlyings, query) : []

  return (
    <div className="set-block" aria-label="F&O universe" data-testid="fo-universe-section">
      <div className="set-block-head">
        <div>
          <h2>F&amp;O universe</h2>
          <p>
            Every underlying with futures and options on NSE, which the Screener ranks. The list and lot sizes come from
            NSE&apos;s <a className="underline" href={LOT_FILE_URL} target="_blank" rel="noreferrer">fo_mktlots.csv</a>, each
            stock&apos;s sector from the Industry column of NSE Indices&apos;{' '}
            <a className="underline" href={SECTOR_FILE_URL} target="_blank" rel="noreferrer">Nifty Total Market list</a>.
            {data?.fetch === 'off'
              ? ' Downloading is off (Settings > Operating values): an administrator uploads the files here.'
              : ' Downloaded each morning before the open; the sectors weekly.'}
          </p>
        </div>
      </div>

      {universe.error && <ErrorNotice message={`Could not load the F&O universe: ${universe.error}`} onRetry={() => void universe.refresh()} className="mb-3" />}
      {!data && !universe.error && <p className="set-inbound-note">Loading the F&amp;O universe…</p>}

      {data && (
        <>
          {data.notice && (
            <div role="alert" className="opv-warning" data-testid="fo-universe-notice">
              <AlertTriangle className="size-4 shrink-0" aria-hidden="true" />
              <p>{data.notice}</p>
            </div>
          )}
          {data.loaded && (
            <ul className="set-inbound-note mb-3 space-y-1" aria-label="Where the universe comes from">
              <li>{listSummary(data)}</li>
              <li>{sectorSummary(data)}</li>
              {data.sectors_error && <li className="opv-hint-bad">The last sector refresh failed: {data.sectors_error}</li>}
              {check && <li className={check.ok ? undefined : 'opv-hint-bad'}>Cross-check: {check.text}</li>}
            </ul>
          )}

          {canEdit ? (
            <div className="opv-add" role="group" aria-label="Load the universe">
              <button
                className="set-btn set-btn-primary"
                disabled={busy || data.fetch === 'off'}
                title={data.fetch === 'off' ? 'Downloading is off in Settings > Operating values' : undefined}
                onClick={() =>
                  void run(async () => `Refreshed from NSE: ${changeSummary(await refreshFoUniverse())}`)
                }
              >
                {busy ? 'Working…' : 'Refresh from NSE now'}
              </button>
              {FILES.map((file) => (
                <label key={file.kind} className="set-field">
                  {file.label}
                  <input
                    ref={(element) => {
                      inputs.current[file.kind] = element
                    }}
                    type="file"
                    accept=".csv,text/csv"
                    disabled={busy}
                    aria-describedby={`fo-file-${file.kind}`}
                    onChange={(e) => {
                      const chosen = e.target.files?.[0]
                      if (chosen) void upload(file.kind, chosen)
                    }}
                  />
                  <small id={`fo-file-${file.kind}`} className="opv-hint">{file.hint}</small>
                </label>
              ))}
            </div>
          ) : (
            <p className="set-inbound-note mt-3">Read-only — SystemAdministrator role required to load the universe.</p>
          )}
          {outcome && (
            <p className={outcome.ok ? 'opv-hint mt-2' : 'opv-hint opv-hint-bad mt-2'} role="status">{outcome.text}</p>
          )}

          {data.loaded && (
            <>
              <label className="set-field mt-4 max-w-sm">
                Find an underlying
                <input type="search" value={query} placeholder="Symbol, name or sector" onChange={(e) => setQuery(e.target.value)} />
              </label>
              <p className="set-inbound-note my-2" aria-live="polite">
                {rows.length} of {data.underlyings.length} shown.
              </p>
              <div className="set-matrix table-scroll">
                <table aria-label="F&O underlyings">
                  <thead>
                    <tr><th>Symbol</th><th>Name</th><th>Lot size</th><th>Sector</th></tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr key={row.symbol}>
                        <td className="mono">{row.symbol}</td>
                        <td>{row.name}</td>
                        <td className="mono">{lotText(row)}</td>
                        <td>{sectorText(row)}</td>
                      </tr>
                    ))}
                    {rows.length === 0 && (
                      <tr><td colSpan={4} className="p-4 text-center text-xs text-muted-foreground">Nothing matches “{query}”.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </div>
  )
}
