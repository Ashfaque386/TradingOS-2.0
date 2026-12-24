'use client'

import { useEffect } from 'react'
import { useRouter } from 'next/navigation'
import { useAuth } from '@/components/shell/auth-provider'
import { ConsoleStateProvider } from './console-state'
import { KillSwitchBanner } from './kill-switch-banner'
import { PhoneBar, SectionTabs, Sidebar } from './navigation'
import { TopBar } from './top-bar'

interface ShellLayoutProps {
  children: React.ReactNode
}

export function ShellLayout({ children }: ShellLayoutProps) {
  const { user, role, isAuthenticated, isLoading, isUnreachable, retrySession, signOut } = useAuth()
  const router = useRouter()

  useEffect(() => {
    // An unreachable server is not a signed-out session: stored tokens are
    // still good, so stay put (the screen below retries) rather than
    // sending the operator to log in again.
    if (!isLoading && !isAuthenticated && !isUnreachable) router.replace('/login')
  }, [isLoading, isAuthenticated, isUnreachable, router])

  if (isUnreachable) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-page p-6">
        <div role="alert" className="max-w-md text-center space-y-3">
          <h1 className="text-xl font-bold">Can&apos;t reach the TradingOS server</h1>
          <p className="text-sm text-ink-2">
            Your session is still saved. Retrying automatically every few seconds.
          </p>
          <button type="button" className="btn btn-primary" onClick={retrySession}>Retry now</button>
        </div>
      </div>
    )
  }

  if (isLoading || !isAuthenticated) return null

  const onLogout = () => {
    void signOut()
    router.replace('/login')
  }

  return (
    <ConsoleStateProvider>
      <div className="shell">
        <a className="skip-link" href="#page">Skip to the page</a>
        <Sidebar />
        <div className="shell-body">
          <TopBar userName={user?.email ?? 'User'} role={role} onLogout={onLogout} />
          <main id="page" className="page">
            <KillSwitchBanner role={role} />
            <SectionTabs />
            {children}
          </main>
        </div>
        <PhoneBar onLogout={onLogout} />
      </div>
    </ConsoleStateProvider>
  )
}
