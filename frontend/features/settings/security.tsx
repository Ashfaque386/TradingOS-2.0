'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { roleLabel, useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { ValuePanels } from '@/features/settings/value-panels'
import { confirmEncryptionKeyCustody, getEncryptionKeyStatus, getJwtSigningKeyStatus, getSignInPolicy, rotateJwtSigningKey } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { many, momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'
import { useQuery } from '@/lib/use-query'

/** Signing in, and the two keys the app keeps. Neither key is ever on the page. */
export function Security() {
  return (
    <>
      <YourSession />
      <ValuePanels page="security" />
      <SigningKey />
      <EncryptionKey />
    </>
  )
}

/** The numbers are the server's own, so they cannot drift from what it enforces. */
function YourSession() {
  const { user } = useAuth()
  const { data, error, refresh } = usePolling(getSignInPolicy, { intervalMs: 600_000 })
  return (
    <Panel title="How you stay signed in">
      {error && !data && <ErrorNotice message={`Could not read the sign-in rules: ${error}`} onRetry={() => void refresh()} />}
      <ul className="set-facts" data-testid="sign-in-policy">
        {user && <li data-testid="signed-in-as">You are {user.email}, {roleLabel(user.role)}.</li>}
        {data && (
          <>
            <li data-testid="session-rule">This browser stays signed in for {many(data.session_days, 'day')} after you last used it. What it holds is renewed every {data.access_token_minutes} minutes and kept where scripts cannot read it.</li>
            <li data-testid="lock-rule">{data.max_failed_attempts} wrong passwords within {data.failure_window_minutes} minutes lock an account for {data.lockout_minutes} minutes, wherever they came from.</li>
          </>
        )}
      </ul>
    </Panel>
  )
}

/** The key every sign-in is signed with: whether it can be trusted, and making a new one. */
function SigningKey() {
  const { role, signOut } = useAuth()
  const router = useRouter()
  const isAdmin = can(role, 'POST /api/v1/system/jwt-signing-key/rotate')
  const { data, error, refresh } = useQuery('signing-key', getJwtSigningKeyStatus, { enabled: isAdmin })
  const [asking, setAsking] = useState(false)
  const [ended, setEnded] = useState<number | null>(null)

  async function signInAgain() {
    try {
      await signOut()
    } catch {
      // The old sign-in has already ended: that is what a new key does.
    }
    router.replace('/login')
  }

  return (
    <Panel
      title="Signing key"
      note="It signs every sign-in, so whoever has it can pretend to be anyone. It is never shown."
      actions={isAdmin && data && ended === null && <button type="button" className={`btn ${data.weak ? 'btn-primary' : ''}`} onClick={() => setAsking(true)}>Make a new key</button>}
    >
      {!isAdmin && <Empty>Only an administrator can see and change this.</Empty>}
      {error && !data && <ErrorNotice message={`Could not read the signing key’s state: ${error}`} onRetry={() => void refresh()} />}
      {ended !== null ? (
        <div className="bits">
          <p role="status">There is a new key. {many(ended, 'sign-in')} ended, yours too.</p>
          <div><button type="button" className="btn btn-primary" onClick={() => void signInAgain()}>Sign in again</button></div>
        </div>
      ) : data && (data.weak ? (
        <p className="notice-warn" role="alert"><b>This key can be guessed.</b> {data.created_by} made it, and {data.weakness}. Make a new one.</p>
      ) : (
        <p><b>It is strong.</b> Made on {momentShort(data.created_at)}{data.created_by === 'system:startup' ? ', when the app started' : ` by ${data.created_by}`}.</p>
      ))}
      {asking && (
        <ConfirmDialog
          title="Make a new signing key"
          description="This signs everyone out at once, you included. There is no grace period: every open page has to sign in again."
          confirmLabel="Make it and sign everyone out"
          busyLabel="Making it…"
          tone="danger"
          onConfirm={async () => setEnded((await rotateJwtSigningKey()).sessions_revoked)}
          onClose={() => setAsking(false)}
        />
      )}
    </Panel>
  )
}

/** The key that seals the saved broker, model and channel details. No backup holds it, on purpose, so
 * the app asks once for each key whether a copy is kept elsewhere, and remembers who said so. */
function EncryptionKey() {
  const { role } = useAuth()
  const isAdmin = can(role, 'POST /api/v1/system/encryption-key/custody')
  const { data, error, refresh } = useQuery('encryption-key', getEncryptionKeyStatus, { enabled: isAdmin })
  const [asking, setAsking] = useState(false)
  const missing = data?.configured && !data.confirmed_at

  return (
    <Panel
      title="Encryption key"
      note="It seals the saved broker, AI and alert details. No backup holds it: if this computer is lost without a copy, they are gone."
      actions={isAdmin && missing && <button type="button" className="btn btn-primary" onClick={() => setAsking(true)}>I have a copy elsewhere</button>}
    >
      <div data-testid="encryption-key-card">
        {!isAdmin && <Empty>Only an administrator can see and change this.</Empty>}
        {error && !data && <ErrorNotice message={`Could not read the encryption key’s state: ${error}`} onRetry={() => void refresh()} />}
        {data && !data.configured && <p className="notice-warn" role="alert"><b>There is no encryption key.</b> Broker, AI and alert details cannot be saved until <code>SECRETS_ENCRYPTION_KEY</code> is set.</p>}
        {data?.configured && data.confirmed_at && <p data-testid="custody-confirmed"><b>A copy is kept elsewhere.</b> {data.confirmed_by} confirmed it on {momentShort(data.confirmed_at)}. Its fingerprint is <code>{data.fingerprint}</code>.</p>}
        {missing && <p className="notice-warn" role="alert" data-testid="custody-missing"><b>Nobody has said a copy is kept elsewhere.</b> It is <code>SECRETS_ENCRYPTION_KEY</code> in the file <code>.env</code> on this computer, fingerprint <code>{data.fingerprint}</code>. Put it in a password manager, then confirm here.</p>}
      </div>
      {asking && data?.fingerprint && (
        <ConfirmDialog
          title="Is a copy kept elsewhere?"
          description={`Confirm only when the key with fingerprint ${data.fingerprint} is in a password manager, or anywhere that survives losing this computer. Your name goes in the audit log.`}
          confirmLabel="It is"
          busyLabel="Saving…"
          onConfirm={async () => {
            try {
              await confirmEncryptionKeyCustody()
            } catch (err) {
              throw new Error(messageOf(err, 'That was not saved.'))
            }
            await refresh()
          }}
          onClose={() => setAsking(false)}
        />
      )}
    </Panel>
  )
}
