'use client'

import { createContext, useContext } from 'react'

// The Content-Security-Policy nonce of this response (proxy.ts makes it, lib/csp.ts says why), for the
// few elements the console renders that the policy only lets through with it: a <style> element, such as
// the chart theme's. Style attributes need no nonce (style-src-attr allows them).
const NonceContext = createContext<string | undefined>(undefined)

export function NonceProvider({ nonce, children }: { nonce: string | undefined; children: React.ReactNode }) {
  return <NonceContext.Provider value={nonce}>{children}</NonceContext.Provider>
}

export function useNonce(): string | undefined {
  return useContext(NonceContext)
}
