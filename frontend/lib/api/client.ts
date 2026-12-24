// The transport under every call: the session, the sign-in, requests, pages and downloads. Plain `fetch`
// (no swr, react-query or axios): the access token is kept in memory, and a 401 is retried once after a
// refresh that every waiting call shares. Pages go through these files and never call `fetch` themselves,
// so signing in and errors are handled in one place.

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000'

export class ApiError extends Error {
  status: number
  /** Seconds the server asked us to wait (`Retry-After`), when it said. */
  retryAfterSeconds?: number
  constructor(status: number, message: string, retryAfterSeconds?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.retryAfterSeconds = retryAfterSeconds
  }
}

function retryAfterOf(res: Response): number | undefined {
  const seconds = Number(res.headers.get('Retry-After'))
  return Number.isFinite(seconds) && seconds > 0 ? seconds : undefined
}

// ---- Session ----
// The access token lives in this module's memory and nowhere else: not localStorage, not a cookie a
// script can read. It is gone when the tab reloads or closes, and the page gets a new one by presenting
// the refresh token -- which the browser holds as an HttpOnly cookie that no script can read, and sends
// only to /api/v1/auth (src/core/web_session.py). So a script injected into the page can use the session
// while the page is open, but cannot carry it away.
let accessToken: string | null = null

// Tokens an earlier version of the console kept in localStorage (the refresh token among them) are
// removed the first time this module loads, so they do not sit there for a script to find.
const LEGACY_TOKENS_KEY = 'tradingos.tokens'
if (typeof window !== 'undefined') {
  try {
    window.localStorage.removeItem(LEGACY_TOKENS_KEY)
  } catch {
    // storage unavailable: nothing could have been kept there either
  }
}

export function getAccessToken(): string | null {
  return accessToken
}

export function isAuthenticated(): boolean {
  return accessToken !== null
}

// Concurrent 401s must not each fire their own refresh (that would race the backend's single-use
// refresh-token rotation and revoke the whole family) -- every caller in flight shares the one
// in-progress refresh. A refresh can fail two very different ways, and treating them the same signs an
// operator out for no reason: the server looked at the refresh token and refused it (the session really
// is over -- forget it), or the server never got to judge it at all (rate-limited, down, network drop --
// the session may be fine, so let the caller retry).
export type RefreshOutcome =
  | { kind: 'ok' }
  | { kind: 'rejected' }
  | { kind: 'transient'; status: number }

let refreshPromise: Promise<RefreshOutcome> | null = null

async function postRefresh(): Promise<RefreshOutcome> {
  try {
    const res = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
      method: 'POST',
      credentials: 'include',
    })
    if (res.status === 429 || res.status >= 500) {
      return { kind: 'transient', status: res.status }
    }
    if (!res.ok) {
      accessToken = null
      return { kind: 'rejected' }
    }
    const data = (await res.json()) as { access_token: string }
    accessToken = data.access_token
    return { kind: 'ok' }
  } catch {
    // fetch() itself rejected: no HTTP response at all (network down, or a response the browser
    // blocked, such as a 429 with no CORS headers).
    return { kind: 'transient', status: 0 }
  }
}

/** Buys a new access token with the refresh cookie. Tabs share one cookie and each refresh retires the
 * token it presents, so two tabs presenting the same one would look like a stolen token being replayed
 * and end the session: the Web Locks API makes them take turns, and the second presents the cookie the
 * first just received. */
export function refreshSession(): Promise<RefreshOutcome> {
  if (!refreshPromise) {
    // `async` because TypeScript 5.9 types the lock's result as a promise of the callback's own promise;
    // an async function flattens it, and runs the same under 5.7.
    const run: () => Promise<RefreshOutcome> =
      typeof navigator !== 'undefined' && navigator.locks
        ? async () => navigator.locks.request('tradingos-session-refresh', postRefresh)
        : postRefresh
    refreshPromise = run().finally(() => {
      refreshPromise = null
    })
  }
  return refreshPromise
}

/** True when a failed API call says nothing about whether the session is
 * valid -- the server was rate-limiting, erroring, or unreachable -- so the
 * caller should retry rather than treat the user as signed out. `fetch()`
 * rejecting with a TypeError (no response at all) counts, as does an
 * ApiError with status 0, 429 or 5xx. A 401/403/404/422 is a real answer. */
export function isTransientError(err: unknown): boolean {
  if (err instanceof ApiError) return err.status === 0 || err.status === 429 || err.status >= 500
  return err instanceof TypeError
}

async function requestWithResponse<T>(
  path: string,
  init: RequestInit = {},
  allowRefresh = true,
): Promise<{ data: T; res: Response }> {
  const token = getAccessToken()
  const headers = new Headers(init.headers)
  if (!headers.has('Content-Type') && init.body !== undefined) {
    headers.set('Content-Type', 'application/json')
  }
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const res = await fetch(`${API_BASE_URL}${path}`, { ...init, headers, credentials: 'include' })

  if (res.status === 401 && allowRefresh && token) {
    const refreshed = await refreshSession()
    if (refreshed.kind === 'ok') return requestWithResponse<T>(path, init, false)
    // The token expired but the refresh couldn't even be judged: surface
    // that as the transient failure it is, not as the original 401 (which
    // would read as "your session is over").
    if (refreshed.kind === 'transient') {
      throw new ApiError(refreshed.status, 'Session refresh is temporarily unavailable')
    }
  }

  if (!res.ok) {
    let detail: unknown = res.statusText
    try {
      const body = await res.json()
      detail = body?.detail ?? detail
    } catch {
      // no JSON body
    }
    throw new ApiError(res.status, typeof detail === 'string' ? detail : JSON.stringify(detail), retryAfterOf(res))
  }

  if (res.status === 204) return { data: undefined as T, res }
  const text = await res.text()
  return { data: (text ? JSON.parse(text) : undefined) as T, res }
}

async function request<T>(path: string, init: RequestInit = {}, allowRefresh = true): Promise<T> {
  return (await requestWithResponse<T>(path, init, allowRefresh)).data
}

export const apiGet = <T>(path: string) => request<T>(path, { method: 'GET' })

/** One page of a list, and how many rows match in all (the server's `X-Total-Count`; the page's own
 * length when the server did not say, which is the case for a list that is not paged). */
export type Page<T> = { items: T[]; total: number }
export async function apiGetPage<T>(path: string): Promise<Page<T>> {
  const { data, res } = await requestWithResponse<T[]>(path, { method: 'GET' })
  const header = res.headers.get('X-Total-Count')
  const total = header === null ? Number.NaN : Number(header)
  return { items: data, total: Number.isFinite(total) ? total : data.length }
}
export const apiPost = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: 'POST', body: body !== undefined ? JSON.stringify(body) : undefined })
export const apiPut = <T>(path: string, body?: unknown, headers?: Record<string, string>) =>
  request<T>(path, { method: 'PUT', body: body !== undefined ? JSON.stringify(body) : undefined, headers })
export const apiPatch = <T>(path: string, body?: unknown, headers?: Record<string, string>) =>
  request<T>(path, { method: 'PATCH', body: body !== undefined ? JSON.stringify(body) : undefined, headers })

/** The `If-Match` header of an edit to the gateway config: the version the person read. The server
 * refuses (409) an edit made on a version that has since been replaced, and one that names none (428). */
export const onConfigVersion = (versionId: number) => ({ 'If-Match': `"${versionId}"` })
export const apiDelete = <T>(path: string) => request<T>(path, { method: 'DELETE' })

// ---- Auth ----
// Role values match src/core/roles.py's Role StrEnum exactly.
export type Role = 'SystemAdministrator' | 'PortfolioManager' | 'RiskManager' | 'ReadOnlyAuditor'

export type CurrentUser = {
  id: string
  email: string
  role: Role
  isActive: boolean
}

function toCurrentUser(data: { id: string; email: string; role: Role; is_active: boolean }): CurrentUser {
  return { id: data.id, email: data.email, role: data.role, isActive: data.is_active }
}

export async function login(email: string, password: string): Promise<CurrentUser> {
  const data = await request<{ access_token: string }>(
    '/api/v1/auth/login',
    { method: 'POST', body: JSON.stringify({ email, password }) },
    false,
  )
  accessToken = data.access_token
  return getMe()
}

// Only the very first account on a fresh system can be registered (it becomes the SystemAdministrator,
// src/api/routes/auth.py); after that an administrator creates accounts (Settings > Users), and this is
// refused with a 403. /auth/register returns the created user only (no tokens), so this signs in right
// after to hand back an authenticated session in one step -- the password never touches disk, here or
// on the backend: it's hashed immediately and only the hash is persisted.
export async function register(email: string, password: string): Promise<CurrentUser> {
  await request<{ id: string; email: string; role: Role; is_active: boolean }>(
    '/api/v1/auth/register',
    { method: 'POST', body: JSON.stringify({ email, password }) },
    false,
  )
  return login(email, password)
}

export type RegistrationStatus = { open: boolean; detail: string }

/** Whether registering is possible at all, so the sign-in page offers it only when it is. Public. */
export const getRegistrationStatus = () =>
  request<RegistrationStatus>('/api/v1/auth/registration-status', { method: 'GET' }, false)

export type SignInPolicy = {
  max_failed_attempts: number
  failure_window_minutes: number
  lockout_minutes: number
  access_token_minutes: number
  session_days: number
}

export const getSignInPolicy = () => apiGet<SignInPolicy>('/api/v1/auth/sign-in-policy')

/** A one-time ticket to open a WebSocket with (src/core/ws_ticket.py): bought with the access token,
 * good for seconds and for one connection, so the token itself never travels in a URL. */
export async function getWsTicket(): Promise<string> {
  const res = await apiPost<{ ticket: string; expires_in: number }>('/api/v1/auth/ws-ticket')
  return res.ticket
}

export async function getMe(): Promise<CurrentUser> {
  const data = await apiGet<{ id: string; email: string; role: Role; is_active: boolean }>(
    '/api/v1/auth/me',
  )
  return toCurrentUser(data)
}

export async function logout(): Promise<void> {
  accessToken = null
  try {
    // The server revokes the refresh token and tells the browser to drop the cookie.
    await fetch(`${API_BASE_URL}/api/v1/auth/logout`, { method: 'POST', credentials: 'include' })
  } catch {
    // best-effort: the token in memory is already gone either way
  }
}

// A file the server only hands to a signed-in user. A plain <a href> cannot carry the Bearer token,
// so the browser would be given a 401 page: fetch it with the token and save the blob instead.
export async function downloadAuthenticated(path: string, fallbackFilename: string): Promise<void> {
  const token = getAccessToken()
  const res = await fetch(`${API_BASE_URL}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    credentials: 'include',
  })
  if (!res.ok) {
    let detail = 'Download failed'
    try {
      const body = (await res.json()) as { detail?: unknown }
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      // not JSON: keep the generic message
    }
    throw new ApiError(res.status, detail)
  }
  const named = /filename="?([^";]+)"?/.exec(res.headers.get('Content-Disposition') ?? '')
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = named?.[1] ?? fallbackFilename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export { API_BASE_URL }
