'use client'

import { Fragment, useEffect, useState } from 'react'
import { ChevronDown, ChevronRight, Download, RefreshCw, Search } from 'lucide-react'
import { roleLabel, useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Menu } from '@/components/ui/menu'
import { PageHeader } from '@/components/ui/page-header'
import { Pager } from '@/components/ui/pager'
import { Empty, Panel } from '@/components/ui/panel'
import { type AuditChainVerifyResult, downloadAuditExport, getAuditFacets, listAuditEntries, verifyAuditChain } from '@/lib/api'
import { actionOptions, actionWords, actorWords, entityLabel, entityOptions } from '@/lib/activity-feed'
import { type AuditFilterState, NO_FILTER, filterFromUrl, filterToUrl, isFiltered, queryFor, rangeProblem, verifyChecks, verifyFailed } from '@/lib/audit'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { useQuery } from '@/lib/use-query'
import { ActorSummaryDialog, EntityTraceDialog } from './drilldowns'
import { EntryDetail } from './entry-detail'

const PAGE_SIZES = [25, 50, 100]
/** The first page follows the log as it grows; a later page stays where the person put it. */
const LIVE_REFRESH_MS = 15_000
const COLUMNS = 6

/** Everything a person or the app did, in order: found by who, what and when, each entry opened to what
 * was recorded, and the chain between them checked. */
export function AuditView() {
  const { role } = useAuth()
  const canView = can(role, 'GET /api/v1/audit/entries')

  const [filter, setFilter] = useState<AuditFilterState>(NO_FILTER)
  const [typedSearch, setTypedSearch] = useState('')
  const [urlRead, setUrlRead] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0])
  const [expanded, setExpanded] = useState<string | null>(null)
  const [trace, setTrace] = useState<string | null>(null)
  const [actorSummary, setActorSummary] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // A link from another page (or a shared address) opens the log already narrowed.
  useEffect(() => {
    // The address bar only exists in the browser, so it is read once here rather than while rendering.
    const fromUrl = filterFromUrl(window.location.search)
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setFilter(fromUrl)
    setTypedSearch(fromUrl.search)
    setUrlRead(true)
  }, [])

  // Keep the address in step with the filters, so the page can be shared or reloaded as it is.
  useEffect(() => {
    if (!urlRead) return
    window.history.replaceState(null, '', `${window.location.pathname}${filterToUrl(filter)}`)
  }, [filter, urlRead])

  // The search box applies a moment after typing stops, so each keystroke is not a request. Nothing is
  // armed while the box already says what is applied: the timer used to run on every load and send a
  // reader who had just pressed Next back to the first page.
  useEffect(() => {
    if (typedSearch === filter.search) return
    const id = setTimeout(() => {
      setFilter((current) => ({ ...current, search: typedSearch }))
      setPage(1)
    }, 300)
    return () => clearTimeout(id)
  }, [typedSearch, filter.search])

  const problem = rangeProblem(filter)
  const query = queryFor(filter)
  const { data: loaded, error: loadError, loading, refresh: reload } = useQuery(
    JSON.stringify([query, page, pageSize]),
    () => listAuditEntries({ ...query, limit: pageSize, offset: (page - 1) * pageSize }),
    { intervalMs: page === 1 ? LIVE_REFRESH_MS : undefined, enabled: canView && urlRead && !problem },
  )
  const { data: facets, error: facetsError } = useQuery('facets', getAuditFacets, { enabled: canView })

  const entries = loaded?.items ?? []
  const total = loaded?.total ?? 0
  const filtered = isFiltered(filter)
  const furtherSet = [filter.entityType, filter.entityId, filter.since, filter.until].some((v) => v.trim() !== '')

  function change(patch: Partial<AuditFilterState>) {
    setFilter((current) => ({ ...current, ...patch }))
    setPage(1)
    setExpanded(null)
  }
  function clearFilters() {
    setTypedSearch('')
    change(NO_FILTER)
  }
  function showOnly(patch: Partial<AuditFilterState>) {
    setTrace(null)
    setActorSummary(null)
    change(patch)
  }

  async function save(format: 'csv' | 'ndjson') {
    setExporting(true)
    setError(null)
    try {
      await downloadAuditExport(format, query)
    } catch (err) {
      setError(messageOf(err, 'The copy was not made. Try again.'))
    } finally {
      setExporting(false)
    }
  }

  if (!canView) return <Restricted role={roleLabel(role)} />

  return (
    <div className="view">
      <PageHeader
        title="Audit log"
        actions={
          <Menu label="Save a copy" title={filtered ? 'Saves the entries the filters show' : 'Saves the whole log'} buttonClassName="btn" button={<><Download aria-hidden="true" /> {exporting ? 'Saving…' : 'Save a copy'}</>}>
            {(close) => (
              <>
                <button type="button" className="menu-item" disabled={exporting || !!problem} onClick={() => { close(); void save('csv') }}>As a spreadsheet (CSV)</button>
                <button type="button" className="menu-item" disabled={exporting || !!problem} onClick={() => { close(); void save('ndjson') }}>As JSON lines (NDJSON)</button>
              </>
            )}
          </Menu>
        }
      >
        Everything a person or the app did, newest first. Each entry is chained to the one before it, so a change to the past would show.
      </PageHeader>
      {error && <ErrorNotice message={error} />}
      <Chain canCheck={can(role, 'POST /api/v1/audit/verify')} />

      <Panel
        title="Entries"
        className="log"
        note={<span data-testid="audit-count">{loaded ? `${total.toLocaleString('en-IN')} ${total === 1 ? 'entry' : 'entries'}${filtered ? ' found' : ''}` : 'Loading…'}</span>}
        actions={
          <div className="panel-actions">
            {filtered && <button type="button" className="btn btn-small" onClick={clearFilters}>Clear the filters</button>}
            <button type="button" className="icon-btn" onClick={() => void reload()} aria-label="Refresh the log" title="Refresh the log"><RefreshCw aria-hidden="true" /></button>
          </div>
        }
      >
        <div className="toolbar">
          <label className="find">
            <Search aria-hidden="true" />
            <input type="search" placeholder="Search the log" aria-label="Search the log" value={typedSearch} onChange={(e) => setTypedSearch(e.target.value)} />
          </label>
          <Choice label="Who" value={filter.actor} options={(facets?.actors ?? []).map((a) => ({ value: a, label: actorWords(a) }))} all="Anyone" onChange={(actor) => change({ actor })} />
          <Choice label="What was done" value={filter.action} options={actionOptions(facets?.actions ?? [])} all="Anything" onChange={(action) => change({ action })} />
        </div>
        <details className="more" open={furtherSet || undefined}>
          <summary>More filters</summary>
          <div className="fields">
            {/* One option per thing: its stored spellings (the middleware's and the app's own) are asked for together. */}
            <Choice label="About" value={filter.entityType} options={entityOptions(facets?.entity_types ?? []).map((o) => ({ value: o.values.join(','), label: o.label }))} all="Anything" onChange={(entityType) => change({ entityType })} />
            <label>Exact id<input className="field-box" value={filter.entityId} onChange={(e) => change({ entityId: e.target.value })} /></label>
            <label>From, India time<input className="field-box" type="datetime-local" value={filter.since} onChange={(e) => change({ since: e.target.value })} /></label>
            <label>To, India time<input className="field-box" type="datetime-local" value={filter.until} onChange={(e) => change({ until: e.target.value })} /></label>
            <label>Rows on a page
              <select className="field-box" value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1) }}>{PAGE_SIZES.map((size) => <option key={size}>{size}</option>)}</select>
            </label>
          </div>
        </details>
        {problem && <ErrorNotice message={problem} />}
        {loadError && <ErrorNotice message={`Could not load the audit log: ${loadError}`} onRetry={() => void reload()} />}
        {facetsError && <p className="note">The lists of who and what could not be loaded ({facetsError}). The search still works.</p>}
        {facets?.truncated && <p className="note">Each list holds the first 500 values; the search finds the rest.</p>}

        {entries.length === 0 ? (
          <Empty role="status">{loading ? 'Loading the log…' : filtered ? 'No entry matches these filters.' : 'The audit log is empty.'}</Empty>
        ) : (
          <div className="table-wrap" aria-busy={loading}>
            <table className="data-table log-table">
              <thead><tr><th scope="col"><span className="sr-only">Open</span></th><th scope="col">When</th><th scope="col" className="wide-only">Who</th><th scope="col">What was done</th><th scope="col" className="wide-only">About</th><th scope="col" className="num wide-only">Entry</th></tr></thead>
              <tbody>
                {entries.map((e) => {
                  const isOpen = expanded === e.id
                  const who = <button type="button" className="name-btn" title="What they have done" onClick={() => setActorSummary(e.actor)}>{actorWords(e.actor)}</button>
                  return (
                    <Fragment key={e.id}>
                      <tr data-entry={e.sequence} data-open={isOpen || undefined}>
                        <td>
                          <button type="button" className="icon-btn" aria-expanded={isOpen} aria-label={`${isOpen ? 'Close' : 'Open'} entry ${e.sequence}`} onClick={() => setExpanded(isOpen ? null : e.id)}>
                            {isOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                          </button>
                        </td>
                        <td className="nowrap">{momentShort(e.created_at)}</td>
                        <td className="wide-only">{who}</td>
                        <td>{actionWords(e.action)}<small className="narrow-only">{who}</small></td>
                        <td className="wide-only">
                          {e.entity_type ? entityLabel(e.entity_type) : '—'}
                          {e.entity_id && <small className="cell-note"><button type="button" className="name-btn" aria-label={`Everything recorded for ${e.entity_id}`} onClick={() => setTrace(e.entity_id)}>{e.entity_id}</button></small>}
                        </td>
                        <td className="num wide-only">{e.sequence}</td>
                      </tr>
                      {isOpen && <tr className="log-open"><td colSpan={COLUMNS}><EntryDetail entry={e} /></td></tr>}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {total > 0 && <Pager total={total} page={page} size={pageSize} noun="entries" onPage={(n) => { setPage(n); setExpanded(null) }} note={page === 1 ? 'New entries appear here by themselves.' : 'This page stays as it is; new entries are on the first one.'} />}
      </Panel>

      {trace && <EntityTraceDialog entityId={trace} onClose={() => setTrace(null)} onShowOnly={() => showOnly({ entityId: trace })} />}
      {actorSummary && <ActorSummaryDialog actor={actorSummary} onClose={() => setActorSummary(null)} onShowOnly={() => showOnly({ actor: actorSummary })} />}
    </div>
  )
}

function Restricted({ role }: { role: string }) {
  return (
    <div className="view">
      <PageHeader title="Audit log" />
      <Panel title="Your role does not include this page">
        <p>The audit log is for the people who watch over the app: a read-only auditor or a system administrator. You are signed in as {role}.</p>
      </Panel>
    </div>
  )
}

/** A drop-down of the values the log holds. A value from the address that is not offered (a stored spelling
 * on its own, say) is still shown. */
function Choice({ label, value, options, all, onChange }: { label: string; value: string; options: { value: string; label: string }[]; all: string; onChange: (value: string) => void }) {
  const shown = value && !options.some((o) => o.value === value) ? [{ value, label: value }, ...options] : options
  return (
    <label className="choice">{label}
      <select className="field-box" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{all}</option>
        {shown.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  )
}

/** Whether the chain between the entries holds. It is neither good nor bad news until it is checked. */
function Chain({ canCheck }: { canCheck: boolean }) {
  const [result, setResult] = useState<AuditChainVerifyResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const failed = result !== null && verifyFailed(result)

  async function check() {
    setBusy(true)
    setError(null)
    try {
      setResult(await verifyAuditChain())
    } catch (err) {
      setError(messageOf(err, 'The check did not finish. Try again.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="chain" aria-label="Is the log intact" data-state={result === null ? 'unknown' : failed ? 'broken' : 'intact'}>
      <div>
        <p role={failed ? 'alert' : 'status'}>
          <b>{result === null ? 'Not checked since you opened this page' : failed ? 'The log has been changed' : 'The log is intact'}</b>
          {result === null ? (canCheck ? 'A check follows the chain from the first entry to the last.' : 'An administrator can follow the chain from the first entry to the last.') : failed ? (result.reason ?? result.db_chain_reason ?? 'The chain does not hold.') : 'Every entry still follows from the one before it.'}
        </p>
        {canCheck && <button type="button" className="btn" onClick={() => void check()} disabled={busy}>{busy ? 'Checking…' : result === null ? 'Check it now' : 'Check it again'}</button>}
      </div>
      {error && <ErrorNotice message={error} />}
      {result && (
        <ul className="state-list" aria-label="What was checked">
          {verifyChecks(result).map((c) => (
            <li key={c.label} data-light={c.ok ? 'green' : 'red'}><b>{c.label}: {c.ok ? 'holds' : 'does not hold'}</b><span>{c.detail}</span></li>
          ))}
        </ul>
      )}
    </section>
  )
}
