'use client'

import { useEffect, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { Check, Copy, ExternalLink, Pencil, RotateCcw } from 'lucide-react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { OutcomeLine, TextBox, useWork } from '@/features/settings/parts'
import {
  type BrokerCredentialStatus,
  deleteBrokerCredentials,
  fallbackBrokerRedirectUri,
  getBrokerLoginUrl,
  listBrokerCredentialStatus,
  writeBrokerCredentials,
  writeBrokerRedirectUri,
} from '@/lib/api'
import { describeQuoteRefusals } from '@/lib/broker-quotes'
import { brokerName, brokerState } from '@/lib/broker-state'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

const SITES: Record<string, { name: string; url: string }> = {
  zerodha: { name: 'Kite Connect', url: 'https://developers.kite.trade/apps' },
  upstox: { name: 'Upstox’s developer page', url: 'https://account.upstox.com/developer/apps' },
}

/** Whom the app trades and reads prices through: one Sign in button each, and the keys behind it. */
export function Brokers() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/broker-credentials/{broker}')
  const { data, error, refresh } = usePolling(listBrokerCredentialStatus, { intervalMs: 60_000 })

  // The broker sends you back here with how its sign-in went. That is read once and leaves the address.
  const params = useSearchParams()
  const [returned] = useState(() => {
    const [broker, oauth] = [params.get('broker'), params.get('oauth')]
    return broker && oauth ? { ok: oauth === 'success', broker: brokerName(broker), why: params.get('error') } : null
  })
  useEffect(() => {
    if (returned) window.history.replaceState(null, '', window.location.pathname)
  }, [returned])

  return (
    <>
      {returned && (returned.ok ? <p className="notice-good" role="status">You are signed in to {returned.broker}.</p> : <p className="notice-error" role="alert">The sign-in to {returned.broker} did not go through: {returned.why ?? 'it gave no reason'}.</p>)}
      {error && !data && <ErrorNotice message={`Could not read the brokers: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <Empty role="status">Loading the brokers…</Empty>}
      {data && (
        <div className="set-pair">
          {data.map((status) => <Broker key={status.broker} status={status} canEdit={canEdit} onChanged={refresh} />)}
        </div>
      )}
    </>
  )
}

function Broker({ status, canEdit, onChanged }: { status: BrokerCredentialStatus; canEdit: boolean; onChanged: () => Promise<void> }) {
  const name = brokerName(status.broker)
  const state = brokerState(status, new Date())
  const refusals = describeQuoteRefusals(status)
  const { busy, outcome, run } = useWork()
  const [length, setLength] = useState<'standard' | 'extended'>('standard')

  const signIn = () =>
    run(async () => {
      const { login_url } = await getBrokerLoginUrl(status.broker, status.broker === 'upstox' ? length : undefined)
      window.location.href = login_url
    }, `Could not open ${name}’s sign-in page.`)

  return (
    <Panel title={name} actions={<span className={`tag ${state.tone ? `tag-${state.tone}` : ''}`}>{state.tag}</span>}>
      <div className="bits" data-testid={`broker-${status.broker}`}>
        <p role={state.tone === 'down' ? 'alert' : undefined}>{state.words}</p>
        {refusals && <p className="notice-warn" data-testid={`quote-refusals-${status.broker}`}>{refusals}</p>}

        {canEdit && status.broker === 'upstox' && (
          <div className="set-line">
            <span>How long to stay signed in</span>
            <Segments calm label="How long to stay signed in" value={length} options={[{ id: 'standard', label: 'One day' }, { id: 'extended', label: 'Extended' }]} onChange={setLength} />
            {length === 'extended' && <small>Works only if Upstox has allowed it for your account.</small>}
          </div>
        )}
        {canEdit && (
          <button type="button" className={`btn set-wide ${state.signedIn ? '' : 'btn-primary'}`} disabled={!status.configured || busy} onClick={() => void signIn()}>
            <ExternalLink aria-hidden="true" /> {state.signedIn ? `Sign in to ${name} again` : `Sign in to ${name}`}
          </button>
        )}
        <OutcomeLine outcome={outcome} />
        {status.broker === 'zerodha' && <p className="note">Zerodha ends every sign-in early in the morning, so sign in again each trading day before the market opens.</p>}

        <details className="set-details" open={!status.configured}>
          <summary>Key, secret and return address</summary>
          <Keys status={status} canEdit={canEdit} onChanged={onChanged} />
        </details>
      </div>
    </Panel>
  )
}

/** What the broker needs to know this app by. Saved once; the key and secret are never shown again. */
function Keys({ status, canEdit, onChanged }: { status: BrokerCredentialStatus; canEdit: boolean; onChanged: () => Promise<void> }) {
  const name = brokerName(status.broker)
  const [key, setKey] = useState('')
  const [secret, setSecret] = useState('')
  // Before there is a key there is nothing to keep an address on: it is held here and sent with the key.
  const [address, setAddress] = useState<string | null>(null)
  const [removing, setRemoving] = useState(false)
  const { busy, outcome, run } = useWork()

  const save = () =>
    run(async () => {
      await writeBrokerCredentials(status.broker, key, secret || undefined, undefined, address ?? undefined)
      setKey('')
      setSecret('')
      setAddress(null)
      await onChanged()
      return 'Saved. Now sign in.'
    }, 'Those were not saved.')

  return (
    <div className="bits">
      <ReturnAddress status={status} canEdit={canEdit} held={address} onHold={setAddress} onChanged={onChanged} />
      {canEdit && (
        <>
          <TextBox secret label="API key" value={key} onChange={setKey} disabled={busy} placeholder={status.configured ? 'Saved. Type a new one to replace it' : undefined} />
          <TextBox secret label="API secret" value={secret} onChange={setSecret} disabled={busy} placeholder={status.configured ? 'Saved. Type a new one to replace it' : undefined} hint="Kept encrypted and never shown again." />
          <div className="set-actions">
            <button type="button" className="btn" disabled={!key || busy} onClick={() => void save()}>Save</button>
            {status.configured && <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setRemoving(true)}>Remove</button>}
          </div>
          <OutcomeLine outcome={outcome} />
        </>
      )}
      {removing && (
        <ConfirmDialog
          title={`Remove ${name}’s key?`}
          description={`Its key, secret and sign-in are deleted and cannot be read back. Prices and orders through ${name} stop until the key and secret are entered again and you sign in.`}
          tone="danger"
          confirmLabel="Remove"
          busyLabel="Removing…"
          onConfirm={async () => {
            await deleteBrokerCredentials(status.broker)
            await onChanged()
          }}
          onClose={() => setRemoving(false)}
        />
      )}
    </div>
  )
}

/** The address the broker sends you back to, which has to be registered with it word for word. */
function ReturnAddress({ status, canEdit, held, onHold, onChanged }: { status: BrokerCredentialStatus; canEdit: boolean; held: string | null; onHold: (value: string | null) => void; onChanged: () => Promise<void> }) {
  const usual = status.default_redirect_uri ?? fallbackBrokerRedirectUri(status.broker)
  const current = held ?? status.redirect_uri ?? usual
  const own = held !== null || Boolean(status.redirect_uri_is_custom)
  const site = SITES[status.broker]
  const [draft, setDraft] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const { busy, outcome, run } = useWork()

  async function apply(value: string | null) {
    if (!status.configured) {
      onHold(value === usual ? null : value)
      setDraft(null)
      return
    }
    const done = await run(async () => {
      await writeBrokerRedirectUri(status.broker, value)
      onHold(null)
      await onChanged()
    }, 'That address was not saved.')
    if (done) setDraft(null)
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(current)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch {
      // No clipboard here (an address without https): the text can still be selected by hand.
    }
  }

  return (
    <div className="set-box">
      <span className="set-box-label">Return address{own && <span className="tag tag-small">Yours</span>}</span>
      {draft === null ? (
        <div className="set-address">
          <code>{current}</code>
          <button type="button" className="icon-btn" onClick={() => void copy()} aria-label="Copy the return address" title="Copy">{copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}</button>
          {canEdit && <button type="button" className="icon-btn" onClick={() => setDraft(current)} aria-label="Change the return address" title="Change"><Pencil aria-hidden="true" /></button>}
          {canEdit && own && <button type="button" className="icon-btn" disabled={busy} onClick={() => void apply(null)} aria-label="Go back to the usual return address" title="Go back to the usual one"><RotateCcw aria-hidden="true" /></button>}
        </div>
      ) : (
        <>
          <input className="ui-input" value={draft} onChange={(event) => setDraft(event.target.value)} spellCheck={false} aria-label="Return address" />
          <div className="set-actions">
            <button type="button" className="btn" disabled={busy || !draft.trim()} onClick={() => void apply(draft.trim())}>{status.configured ? 'Save the address' : 'Use this address'}</button>
            <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => setDraft(null)}>Cancel</button>
          </div>
        </>
      )}
      <OutcomeLine outcome={outcome} />
      <small>
        {held !== null && !status.configured && 'It is saved together with the key. '}
        Register this exact address on <a className="more-link" href={site?.url} target="_blank" rel="noreferrer">{site?.name ?? 'the broker’s developer page'}</a> when you create the app there. The site in it may be yours; the path after it must stay as it is.
      </small>
    </div>
  )
}
