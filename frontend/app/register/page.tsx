'use client'

import { FormEvent, useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { AlertCircle, Loader2, WifiOff } from 'lucide-react'
import { AuthFrame } from '@/components/shell/auth-frame'
import { useAuth } from '@/components/shell/auth-provider'
import { ApiError } from '@/lib/api'
import { refusalMessage } from '@/lib/auth-errors'
import { useRegistrationStatus } from '@/lib/use-registration-status'

type Status = 'idle' | 'loading' | 'invalid' | 'conflict' | 'network'

export default function RegisterPage() {
  const router = useRouter()
  const { isAuthenticated, isLoading, signUp } = useAuth()
  const registration = useRegistrationStatus()
  const closed = registration.kind === 'known' && !registration.status.open
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [status, setStatus] = useState<Status>('idle')
  const [refusal, setRefusal] = useState<string | null>(null)

  useEffect(() => {
    if (!isLoading && isAuthenticated) router.replace('/')
  }, [isLoading, isAuthenticated, router])

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!email || !/^\S+@\S+\.\S+$/.test(email) || password.length < 8 || password !== confirmPassword) {
      setStatus('invalid')
      return
    }
    setStatus('loading')
    try {
      await signUp(email, password)
      router.push('/')
    } catch (err) {
      if (err instanceof ApiError && err.status === 400 && /already|exist|registered/i.test(err.message)) {
        setStatus('conflict')
      } else if (err instanceof ApiError) {
        // The server's own reason (a refused or invalid registration, too many attempts), not a
        // guess that every 4xx means a duplicate e-mail.
        setRefusal(refusalMessage(err))
        setStatus('invalid')
      } else {
        setStatus('network')
      }
    }
  }

  return (
    <AuthFrame
      titleId="register-title"
      title="Create the first account"
      lead="This app has no accounts yet. The first one becomes its System Administrator; every account after it is made by an administrator."
    >
      {closed && (
        <div className="signin-alert" role="status">
          <AlertCircle className="size-4 shrink-0" />
          <span>{registration.kind === 'known' ? registration.status.detail : ''}</span>
        </div>
      )}
      <form className="signin-form" onSubmit={handleSubmit} noValidate hidden={closed}>
        <label className="signin-field"><span>Email address</span><input aria-label="Email address" type="email" value={email} onChange={(event) => setEmail(event.target.value)} autoComplete="email" /></label>
        <label className="signin-field"><span>Password</span><input aria-label="Password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} placeholder="At least 8 characters" autoComplete="new-password" /></label>
        <label className="signin-field"><span>Confirm password</span><input aria-label="Confirm password" type="password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} autoComplete="new-password" /></label>
        {status === 'invalid' && (
          <div className="signin-alert" role="alert">
            <AlertCircle className="size-4 shrink-0" />
            <span>
              {!email || !/^\S+@\S+\.\S+$/.test(email)
                ? 'Enter a valid email address.'
                : password.length < 8
                  ? 'Password must be at least 8 characters.'
                  : password !== confirmPassword
                    ? 'Passwords do not match.'
                    : refusal ?? 'Could not create the account. Check the details and try again.'}
            </span>
          </div>
        )}
        {status === 'conflict' && <div className="signin-alert" role="alert"><AlertCircle className="size-4 shrink-0" /><span>An account with this email already exists. Sign in instead, or ask an administrator to reset it.</span></div>}
        {status === 'network' && <div className="signin-alert signin-alert-network" role="alert"><WifiOff className="size-4 shrink-0" /><span>Connectivity error: the server could not be reached. Try again.</span></div>}
        <button type="submit" disabled={status === 'loading' || closed} className="signin-submit">{status === 'loading' ? <><Loader2 className="size-4 animate-spin" />Creating the account…</> : 'Create account'}</button>
      </form>
      <p className="signin-foot">
        Already have an account? <Link href="/login">Sign in</Link>
      </p>
    </AuthFrame>
  )
}
