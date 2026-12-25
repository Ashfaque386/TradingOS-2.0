'use client'

import { useState } from 'react'
import type { AuditLogEntry } from '@/lib/api'
import { indiaStamp } from '@/lib/time'

/** One hash, whole, with a button to copy it: an auditor compares these, so they are never shortened here. */
function HashField({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // clipboard unavailable (insecure origin, denied): the value is still on screen to select
    }
  }
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        <code data-testid="audit-hash">{value}</code>
        <button type="button" className="btn btn-small btn-quiet" onClick={() => void copy()} aria-label={`Copy ${label.toLowerCase()}`}>{copied ? 'Copied' : 'Copy'}</button>
      </dd>
    </div>
  )
}

/** Everything a log entry holds: what was recorded, and the two hashes that chain it to the entry before. */
export function EntryDetail({ entry }: { entry: AuditLogEntry }) {
  return (
    <div className="entry">
      <dl>
        <div><dt>Recorded at</dt><dd>{indiaStamp(entry.created_at)} India time</dd></div>
        <div><dt>Stored as</dt><dd><code>{entry.action}</code></dd></div>
        <div><dt>By</dt><dd><code>{entry.actor}</code></dd></div>
        {entry.correlation_id && <div><dt>Request</dt><dd><code>{entry.correlation_id}</code></dd></div>}
        <HashField label="Hash of the entry before" value={entry.previous_hash} />
        <HashField label="Hash of this entry" value={entry.hash} />
      </dl>
      {entry.details === null ? <p className="note">No details were recorded.</p> : <pre className="prompt">{JSON.stringify(entry.details, null, 2)}</pre>}
    </div>
  )
}
