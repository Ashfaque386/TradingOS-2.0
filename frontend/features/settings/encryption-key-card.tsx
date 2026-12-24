'use client'

import { useState } from 'react'
import { AlertTriangle, CheckCircle2, KeyRound } from 'lucide-react'
import { type EncryptionKeyStatus, ApiError, confirmEncryptionKeyCustody, getEncryptionKeyStatus } from '@/lib/api'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { can } from '@/lib/permissions'
import { indiaStamp } from '@/lib/time'
import { useQuery } from '@/lib/use-query'

// SECRETS_ENCRYPTION_KEY seals the saved broker, LLM and notification credentials. No backup holds it, on
// purpose, so if this machine is lost and the key was kept nowhere else, those credentials are gone whatever
// is restored. The app cannot do the keeping; it asks, once per key, and remembers who said it was done.
// Shown by fingerprint only (src/security/key_custody.py).

export function EncryptionKeyCard() {
  const { role } = useAuth()
  const isAdmin = can(role, 'POST /api/v1/system/encryption-key/custody')
  const query = useQuery('encryption-key', getEncryptionKeyStatus, { enabled: isAdmin })
  const [saved, setSaved] = useState<EncryptionKeyStatus | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [confirming, setConfirming] = useState(false)
  const status = saved ?? query.data ?? null
  const error = saveError ?? (query.error ? `Could not read the encryption key status: ${query.error}` : null)

  return (
    <div className="set-block" aria-label="Encryption key" data-testid="encryption-key-card">
      <div className="set-block-head">
        <div>
          <h2>Encryption key</h2>
          <p>The key that seals the saved credentials. No backup holds it; keep a copy off this machine.</p>
        </div>
      </div>

      {!isAdmin && <p className="text-xs text-muted-foreground">Read-only — SystemAdministrator role required.</p>}
      {error && <div role="alert" className="mb-3 rounded-lg border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200">{error}</div>}

      {isAdmin && status && !status.configured && (
        <div role="alert" className="set-dualcontrol-banner">
          <AlertTriangle className="size-4" />
          <div>
            <strong>No encryption key is set</strong>
            <p>Broker, LLM and notification credentials cannot be saved until <code>SECRETS_ENCRYPTION_KEY</code> is set.</p>
          </div>
        </div>
      )}

      {isAdmin && status?.configured && (
        <>
          {status.confirmed_at ? (
            <div className="set-dualcontrol-banner" data-testid="custody-confirmed">
              <CheckCircle2 className="size-4" />
              <div>
                <strong>Kept off this machine</strong>
                <p>
                  {status.confirmed_by} confirmed it on {indiaStamp(status.confirmed_at)} IST. Key fingerprint{' '}
                  <code>{status.fingerprint}</code>.
                </p>
              </div>
            </div>
          ) : (
            <div role="alert" className="set-dualcontrol-banner" data-testid="custody-missing">
              <AlertTriangle className="size-4" />
              <div>
                <strong>Not yet known to be kept elsewhere</strong>
                <p>
                  The key is <code>SECRETS_ENCRYPTION_KEY</code> in <code>.env</code> on this machine (fingerprint{' '}
                  <code>{status.fingerprint}</code>). Copy it into a password manager, then confirm here.
                </p>
              </div>
            </div>
          )}
          {!status.confirmed_at && (
            <div className="mt-4">
              <button className="set-btn set-btn-primary" onClick={() => setConfirming(true)}>
                <KeyRound className="size-3.5" /> I have stored the key elsewhere
              </button>
            </div>
          )}
        </>
      )}

      {confirming && status?.fingerprint && (
        <ConfirmDialog
          title="Confirm the key is stored elsewhere"
          description={`Only confirm once the key with fingerprint ${status.fingerprint} is in a password manager or another place that survives losing this machine. The confirmation is written to the audit log with your name.`}
          confirmLabel="Confirm"
          busyLabel="Confirming…"
          onConfirm={async () => {
            try {
              setSaved(await confirmEncryptionKeyCustody())
              setSaveError(null)
            } catch (err) {
              setSaveError(err instanceof ApiError ? err.message : 'The confirmation was not saved')
            }
          }}
          onClose={() => setConfirming(false)}
        />
      )}
    </div>
  )
}
