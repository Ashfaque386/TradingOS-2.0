'use client'

import { FormEvent, useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { AlertCircle, Loader2, WifiOff } from 'lucide-react'
import { AuthFrame } from '@/components/shell/auth-frame'
import { useAuth } from '@/components/shell/auth-provider'
import { refusalMessage } from '@/lib/auth-errors'
import { ApiError } from '@/lib/api'
import { useRegistrationStatus } from '@/lib/use-registration-status'

export default function LoginPage() {
  const router = useRouter()
  const { isAuthenticated, isLoading, signIn } = useAuth()
  const registration = useRegistrationStatus()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [status, setStatus] = useState<'idle' | 'loading' | 'invalid' | 'network' | 'refused'>('idle')
  const [refusal, setRefusal] = useState<string | null>(null)

  useEffect(() => {
    if (!isLoading && isAuthenticated) router.replace('/')
  }, [isLoading, isAuthenticated, router])

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!email || !/^\S+@\S+\.\S+$/.test(email) || !password) {
      setStatus('invalid')
      return
    }
    setStatus('loading')
    try {
      await signIn(email, password)
      router.push('/')
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setStatus('invalid')
      } else {
        // Say what the server said (too many attempts, locked, a fault); only a call that never
        // reached the server is a connectivity problem.
        const refused = refusalMessage(err)
        setRefusal(refused)
        setStatus(refused ? 'refused' : 'network')
      }
    }
  }

  return (
    <AuthFrame titleId="login-title" title="Sign in" lead="Use the account an administrator made for you.">
      <form className="signin-form" onSubmit={handleSubmit} noValidate>
        <label className="signin-field"><span>Email address</span><input aria-label="Email address" type="email" value={email} onChange={(event) => setEmail(event.target.value)} autoComplete="email" /></label>
        <label className="signin-field"><span>Password</span><input aria-label="Password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></label>
        {status === 'invalid' && <div className="signin-alert" role="alert"><AlertCircle className="size-4 shrink-0" /><span>{email || password ? 'Invalid credentials. Check your email and password.' : 'Enter a valid email and password to continue.'}</span></div>}
        {status === 'refused' && <div className="signin-alert" role="alert"><AlertCircle className="size-4 shrink-0" /><span>{refusal}</span></div>}
        {status === 'network' && <div className="signin-alert signin-alert-network" role="alert"><WifiOff className="size-4 shrink-0" /><span>Connectivity error: the server could not be reached. Try again.</span></div>}
        <button type="submit" disabled={status === 'loading'} className="signin-submit">{status === 'loading' ? <><Loader2 className="size-4 animate-spin" />Signing in…</> : 'Sign in'}</button>
      </form>
      {registration.kind === 'known' && (
        <p className="signin-foot">
          {registration.status.open ? (
            <>
              No account yet? <Link href="/register">Create the first account</Link>
            </>
          ) : (
            'Accounts are created by an administrator.'
          )}
        </p>
      )}
    </AuthFrame>
  )
}
