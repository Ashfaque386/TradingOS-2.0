'use client'

import { type FormEvent, useState } from 'react'
import { roleLabel, useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { type Outcome, OutcomeLine, TextBox } from '@/features/settings/parts'
import {
  type AdminUser,
  type Role,
  changeAdminUserRole,
  createAdminUser,
  deactivateAdminUser,
  listAdminUsers,
  reactivateAdminUser,
  revokeAdminUserSessions,
  unlockAdminUser,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { many } from '@/lib/format'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'
import { ASSIGNABLE_ROLES, ROLE_MEANING, accountState, newAccountProblem, roleChangedText, usersSummary } from '@/lib/users'

type Asking = { kind: 'deactivate' | 'sign-out'; user: AdminUser }

/** Who can sign in, and as what. Only an administrator sees it, on the server too. */
export function Users() {
  const { role, user: me } = useAuth()
  const allowed = can(role, 'GET /api/v1/admin/users')
  const { data, error, refresh } = usePolling(listAdminUsers, { intervalMs: 30_000, enabled: allowed })
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [asking, setAsking] = useState<Asking | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const now = new Date()

  if (!allowed) return <Panel title="Who can sign in"><Empty>Only an administrator can see and change the accounts.</Empty></Panel>
  if (!data) return error ? <ErrorNotice message={`Could not read the accounts: ${error}`} onRetry={() => void refresh()} /> : <Empty role="status">Loading the accounts…</Empty>

  async function act(target: AdminUser, work: () => Promise<unknown>, done: string) {
    setBusyId(target.id)
    setOutcome(null)
    try {
      await work()
      setOutcome({ ok: true, text: done })
    } catch (err) {
      setOutcome({ ok: false, text: messageOf(err, 'That did not go through.') })
    } finally {
      setBusyId(null)
      await refresh()
    }
  }

  return (
    <div className="view" data-testid="users-section">
      <OutcomeLine outcome={outcome} testId="users-result" />
      <Panel title="Who can sign in" note={usersSummary(data, now)}>
        <ul className="set-rows">
          {data.map((u) => {
            const state = accountState(u, now)
            const busy = busyId === u.id
            return (
              <li key={u.id} className="set-row set-row-many" data-testid="user-row" data-email={u.email} data-state={state.kind}>
                <div className="set-row-text">
                  <b>{u.email}</b>{u.id === me?.id && ' (you)'}
                  {state.kind !== 'active' && <span className={`tag tag-small ${state.kind === 'locked' ? 'tag-warn' : ''}`} data-testid="user-state">{state.label}</span>}
                  <p>{ROLE_MEANING[u.role]}.</p>
                </div>
                <div className="set-row-control">
                  <select
                    className="field-box"
                    aria-label={`Role of ${u.email}`}
                    value={u.role}
                    disabled={busy}
                    onChange={(event) => {
                      const next = event.target.value as Role
                      void act(u, () => changeAdminUserRole(u.id, next), roleChangedText(u.email, next))
                    }}
                  >
                    {ASSIGNABLE_ROLES.map((r) => <option key={r} value={r}>{roleLabel(r)}</option>)}
                  </select>
                  {state.kind === 'locked' && <button type="button" className="btn" disabled={busy} onClick={() => void act(u, () => unlockAdminUser(u.id), `${u.email} can sign in again.`)}>Unlock</button>}
                  <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => setAsking({ kind: 'sign-out', user: u })} aria-label={`Sign out ${u.email} everywhere`}>Sign out</button>
                  {u.is_active ? (
                    <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setAsking({ kind: 'deactivate', user: u })}>Deactivate</button>
                  ) : (
                    <button type="button" className="btn" disabled={busy} onClick={() => void act(u, () => reactivateAdminUser(u.id), `${u.email} can sign in again.`)}>Reactivate</button>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      </Panel>
      <AddSomeone
        onDone={(done) => {
          setOutcome(done)
          if (done.ok) void refresh()
        }}
      />

      {asking?.kind === 'deactivate' && (
        <ConfirmDialog
          title={`Deactivate ${asking.user.email}`}
          description="They are signed out at once and cannot sign in again until you reactivate the account. Nothing they did is deleted. The last active administrator cannot be deactivated."
          confirmLabel="Deactivate"
          busyLabel="Deactivating…"
          tone="danger"
          phrase={asking.user.email}
          onConfirm={async () => {
            await deactivateAdminUser(asking.user.id)
            setOutcome({ ok: true, text: `${asking.user.email} is deactivated.` })
            await refresh()
          }}
          onClose={() => setAsking(null)}
        />
      )}
      {asking?.kind === 'sign-out' && (
        <ConfirmDialog
          title={`Sign ${asking.user.email} out everywhere`}
          description="Every sign-in of theirs ends, on every device. A page they already have open keeps working for up to 15 minutes."
          confirmLabel="Sign out everywhere"
          busyLabel="Signing out…"
          tone="danger"
          onConfirm={async () => {
            const result = await revokeAdminUserSessions(asking.user.id)
            setOutcome({ ok: true, text: `${many(result.revoked_count, 'sign-in')} of ${asking.user.email} ended.` })
          }}
          onClose={() => setAsking(null)}
        />
      )}
    </div>
  )
}

/** Nobody can register themselves once the first account exists: this is how another person gets in. */
function AddSomeone({ onDone }: { onDone: (outcome: Outcome) => void }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState<Role>('ReadOnlyAuditor')
  const [busy, setBusy] = useState(false)
  const problem = newAccountProblem(email, password)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (problem) return
    setBusy(true)
    try {
      const created = await createAdminUser(email.trim(), password, role)
      setEmail('')
      setPassword('')
      onDone({ ok: true, text: `Created ${created.email} as ${roleLabel(created.role)}. Give them the password yourself; they can sign in now.` })
    } catch (err) {
      onDone({ ok: false, text: messageOf(err, 'The account was not created.') })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="Add someone" note="People cannot register themselves. Make the account here and give them the password.">
      <form className="fields" onSubmit={(event) => void submit(event)} aria-label="Add someone">
        <TextBox type="email" label="Email address" value={email} onChange={setEmail} disabled={busy} />
        <TextBox secret label="First password" value={password} onChange={setPassword} disabled={busy} />
        <label className="set-box">
          <span className="set-box-label">Role</span>
          <select className="field-box" value={role} disabled={busy} onChange={(event) => setRole(event.target.value as Role)}>
            {ASSIGNABLE_ROLES.map((r) => <option key={r} value={r}>{roleLabel(r)}</option>)}
          </select>
        </label>
        <button type="submit" className="btn btn-primary" disabled={busy || problem !== null}>{busy ? 'Adding…' : 'Add'}</button>
      </form>
      <p className="note">{ROLE_MEANING[role]}.</p>
      {(email !== '' && password !== '') && problem && <p className="set-row-error" role="alert">{problem}</p>}
    </Panel>
  )
}
