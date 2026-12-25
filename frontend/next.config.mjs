import { readFileSync } from 'node:fs'

/** @type {import('next').NextConfig} */

// Sent with every response, static files included. The Content-Security-Policy (which needs a nonce per
// response) is set by proxy.ts. Strict-Transport-Security is deliberately not here: it belongs where TLS
// ends (a reverse proxy or the platform), because a browser that sees it refuses plain HTTP to this host
// for a year.
const securityHeaders = [
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'X-Frame-Options', value: 'DENY' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
  { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=()' },
  { key: 'Cross-Origin-Opener-Policy', value: 'same-origin' },
]

// Every address the console used before its pages were regrouped, so bookmarks and the links in messages
// already sent keep working. A query (?symbol=INFY) is carried over. Temporary (307), not permanent: a
// browser that kept a permanent one would go on using it after a rollback.
const oldAddresses = JSON.parse(readFileSync(new URL('./lib/old-addresses.json', import.meta.url), 'utf8'))

// A tab, section or view that became a page of its own, or part of another: matched before the addresses
// above, which would otherwise take the whole page's traffic.
const oldTabs = JSON.parse(readFileSync(new URL('./lib/old-tabs.json', import.meta.url), 'utf8'))

const nextConfig = {
  // Only for the root Dockerfile's build — Vercel (which sets VERCEL=1
  // during its own builds) manages its own serverless output and this
  // conflicts with it, so never set it there.
  ...(process.env.VERCEL ? {} : { output: 'standalone' }),
  typescript: {
    ignoreBuildErrors: false,
  },
  images: {
    unoptimized: true,
  },
  // The framework announces itself on every response; nothing needs to know which one it is.
  poweredByHeader: false,
  async redirects() {
    return [
      ...oldTabs.map(({ from, key, value, to }) => ({ source: from, has: [{ type: 'query', key, value }], destination: to, permanent: false })),
      ...oldAddresses.map(({ from, to }) => ({ source: from, destination: to, permanent: false })),
    ]
  },
  async headers() {
    return [{ source: '/:path*', headers: securityHeaders }]
  },
}

export default nextConfig
