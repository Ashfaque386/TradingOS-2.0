import type { Metadata, Viewport } from 'next'
import { headers } from 'next/headers'
import { connection } from 'next/server'
import { Schibsted_Grotesk } from 'next/font/google'
import '@/styles/globals.css'
import { AuthProvider } from '@/components/shell/auth-provider'
import { NonceProvider } from '@/components/shell/nonce-provider'
import { PreferencesProvider } from '@/components/shell/preferences-provider'
import { CommandPalette } from '@/components/shell/command-palette'
import { startScript } from '@/lib/theme'

// The console's typeface (the Phase 2 design direction, docs/design/today-options.html): served from
// this app's own origin by next/font, so it needs no third-party request and no CSP exception.
const sans = Schibsted_Grotesk({ subsets: ['latin'], variable: '--font-sans', display: 'swap' })

export const metadata: Metadata = {
  title: 'TradingOS 2.0',
  description: 'Your trading desk for NSE: the day, the trades, the markets and the agents that watch them',
  icons: {
    icon: [
      {
        url: '/icon-light-32x32.png',
        media: '(prefers-color-scheme: light)',
      },
      {
        url: '/icon-dark-32x32.png',
        media: '(prefers-color-scheme: dark)',
      },
      {
        url: '/icon.svg',
        type: 'image/svg+xml',
      },
    ],
    apple: '/apple-icon.png',
  },
}

export const viewport: Viewport = {
  colorScheme: 'dark light',
  themeColor: [
    { media: '(prefers-color-scheme: dark)', color: '#0f1320' },
    { media: '(prefers-color-scheme: light)', color: '#f4f6fb' },
  ],
  width: 'device-width',
  initialScale: 1,
  userScalable: true,
}

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode
}>) {
  // Render for each request, not once at build: the Content-Security-Policy carries a nonce that is
  // different for every response (proxy.ts), and Next can only put it on the scripts of a page it renders
  // per request. The console is behind a sign-in and has nothing to gain from being a static file.
  await connection()
  // The same nonce for the few <style> elements the console renders itself (the chart theme).
  const nonce = (await headers()).get('x-nonce') ?? undefined
  // The saved theme is applied by a script in <head> that runs before the first paint
  // (node_modules/next/dist/docs/01-app/02-guides/preventing-flash-before-hydration.md). It changes
  // <html>'s attributes before React hydrates, hence suppressHydrationWarning there; it carries the
  // response's nonce, as the CSP requires of every script.
  return (
    <html lang="en" className={sans.variable} suppressHydrationWarning>
      <head>
        <script nonce={nonce} suppressHydrationWarning dangerouslySetInnerHTML={{ __html: startScript() }} />
      </head>
      <body className="antialiased">
        <NonceProvider nonce={nonce}>
          <PreferencesProvider>
            <AuthProvider>
              {children}
              <CommandPalette />
            </AuthProvider>
          </PreferencesProvider>
        </NonceProvider>
      </body>
    </html>
  )
}
