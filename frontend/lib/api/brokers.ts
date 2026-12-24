// Broker accounts, their sign-in, and the checks on their data.
import { API_BASE_URL, apiDelete, apiGet, apiPost, apiPut, downloadAuthenticated } from './client'

// ---- Broker credentials (write-only) ----
export type BrokerTokenStatus = 'valid' | 'expired' | 'never-connected'
export type BrokerCredentialStatus = {
  broker: string
  configured: boolean
  token_status: BrokerTokenStatus
  token_expires_at: string | null
  // Always set by the backend (custom override, else the default) -- it has
  // to be registered with the broker before they'll issue an API key.
  redirect_uri: string | null
  default_redirect_uri?: string | null
  redirect_uri_is_custom?: boolean
  token_duration: string | null
  // What the broker itself last said about these credentials -- which the clock-derived
  // `token_status` cannot know. Set while its quote feed is being refused (HTTP 401/403);
  // null means "no rejection known", not "accepted".
  feed_rejection_status?: number | null
  feed_rejection_detail?: string | null
  feed_rejected_at?: string | null
  // Quotes this broker answered that were not acted on because the exchange's own stamp on them was
  // from a previous day (or too old), since the credentials last changed.
  quotes_refused_count?: number
  quotes_refused_last_symbol?: string | null
  quotes_refused_last_reason?: string | null
  quotes_refused_last_at?: string | null
}
export const listBrokerCredentialStatus = () => apiGet<BrokerCredentialStatus[]>('/api/v1/broker-credentials')
export type BrokerCircuitBreakerStatus = {
  broker: string
  state: 'closed' | 'open'
  consecutive_failures: number
  failure_threshold: number
  cooldown_remaining_seconds: number | null
}
export const listBrokerCircuitBreakerStatus = () =>
  apiGet<BrokerCircuitBreakerStatus[]>('/api/v1/broker-credentials/circuit-breaker')
export const writeBrokerCredentials = (broker: string, apiKey: string, apiSecret?: string, accessToken?: string, redirectUri?: string) =>
  apiPost<void>(`/api/v1/broker-credentials/${broker}`, {
    api_key: apiKey,
    api_secret: apiSecret || null,
    access_token: accessToken || null,
    ...(redirectUri ? { redirect_uri: redirectUri } : {}),
  })
// null resets to the default callback URL.
export const writeBrokerRedirectUri = (broker: string, redirectUri: string | null) =>
  apiPut<void>(`/api/v1/broker-credentials/${broker}/redirect-uri`, { redirect_uri: redirectUri })
// Shown only if the status call itself failed -- the backend's value wins.
export const fallbackBrokerRedirectUri = (broker: string) =>
  `${API_BASE_URL}/api/v1/broker-credentials/${broker}/callback`
export const deleteBrokerCredentials = (broker: string) => apiDelete<void>(`/api/v1/broker-credentials/${broker}`)

// ---- Broker OAuth (real Zerodha/Upstox login completion) ----
export type BrokerOAuthLoginUrl = { login_url: string; redirect_uri: string }
export const getBrokerLoginUrl = (broker: string, duration?: 'standard' | 'extended') =>
  apiGet<BrokerOAuthLoginUrl>(
    `/api/v1/broker-credentials/${broker}/login-url${duration ? `?duration=${duration}` : ''}`
  )

// ---- Gap G17: Upstox's quote recordings and the brokers' closes compared ----
export type BrokerRecording = { name: string; session: 'open' | 'closed'; captured_at: string; size_bytes: number }
export type BrokerRecordings = { recordings: BrokerRecording[]; still_needed: ('open' | 'closed')[] }
export const getBrokerRecordings = () => apiGet<BrokerRecordings>('/api/v1/market-data/broker-recordings')
export const downloadBrokerRecording = (name: string) =>
  downloadAuthenticated(`/api/v1/market-data/broker-recordings/${encodeURIComponent(name)}`, name)
export type BrokerComparison = {
  symbol: string
  start: string
  end: string
  days_compared: number
  days_differing: number
  max_difference_pct: number | null
  only_zerodha: number
  only_upstox: number
  /** Each day the ratio of Zerodha's close to Upstox's moves: an adjustment that differs. */
  steps: { day: string; ratio_before: number; ratio_after: number }[]
  largest: { day: string; zerodha_close: number; upstox_close: number; difference_pct: number }[]
}
export const compareBrokerCloses = (symbol: string, days = 400) =>
  apiGet<BrokerComparison>(`/api/v1/market-data/broker-comparison?symbol=${encodeURIComponent(symbol)}&days=${days}`)
