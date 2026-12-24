// Chat with the agents.
import { API_BASE_URL, apiDelete, ApiError, apiGet, apiPatch, apiPost, downloadAuthenticated, getAccessToken, refreshSession } from './client'

// ---- Chat (Phase 22, docs/phase20-old-vs-new-comparison.md item 16) ----
// The backend (src/api/routes/chat.py) has been real since well before this
// page existed -- session CRUD, search, pin, per-session model switch,
// streaming replies over SSE, abort, export. This is a pure frontend build
// over an API that needed nothing added.
export type ChatSession = {
  id: string
  title: string
  model: string | null
  pinned: boolean
  created_by: string
  created_at: string
  updated_at: string
}
export type ChatMessage = {
  id: string
  session_id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  provider: string | null
  aborted: boolean
  created_at: string
}
export const listChatSessions = (params?: { search?: string; pinnedOnly?: boolean }) => {
  const qs = new URLSearchParams()
  if (params?.search) qs.set('search', params.search)
  if (params?.pinnedOnly) qs.set('pinned_only', 'true')
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return apiGet<ChatSession[]>(`/api/v1/chat/sessions${suffix}`)
}
export const createChatSession = (input: { title?: string; model?: string }) =>
  apiPost<ChatSession>('/api/v1/chat/sessions', input)
export const updateChatSession = (
  sessionId: string,
  input: { title?: string; model?: string; clear_model?: boolean; pinned?: boolean }
) => apiPatch<ChatSession>(`/api/v1/chat/sessions/${sessionId}`, input)
export const deleteChatSession = (sessionId: string) =>
  apiDelete<void>(`/api/v1/chat/sessions/${sessionId}`)
export const listChatMessages = (sessionId: string) =>
  apiGet<ChatMessage[]>(`/api/v1/chat/sessions/${sessionId}/messages`)
export const abortChatMessage = (sessionId: string) =>
  apiPost<void>(`/api/v1/chat/sessions/${sessionId}/abort`)
export const downloadChatExport = (sessionId: string, format: 'markdown' | 'json' = 'markdown') =>
  downloadAuthenticated(
    `/api/v1/chat/sessions/${sessionId}/export?format=${format}`,
    `chat_${sessionId}.${format === 'json' ? 'json' : 'md'}`
  )

export type ChatStreamChunk = { text: string; done: boolean; provider: string | null }

/** Consumes `POST .../messages`'s `text/event-stream` body directly (no
 * `EventSource`: it can't send a POST body or an Authorization header) --
 * this codebase's first streaming consumer on the frontend, so this
 * function owns the raw fetch + reader loop rather than going through
 * `request()`, which only ever returns parsed JSON. One 401-refresh retry,
 * mirroring `request()`'s own logic, since a long-lived chat session is
 * exactly where an access token is likely to expire mid-use. */
export async function streamChatMessage(
  sessionId: string,
  content: string,
  onChunk: (chunk: ChatStreamChunk) => void,
  _isRetry = false
): Promise<void> {
  const token = getAccessToken()
  const res = await fetch(`${API_BASE_URL}/api/v1/chat/sessions/${sessionId}/messages`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ content }),
    credentials: 'include',
  })

  if (res.status === 401 && !_isRetry && token) {
    const refreshed = await refreshSession()
    if (refreshed.kind === 'ok') return streamChatMessage(sessionId, content, onChunk, true)
    if (refreshed.kind === 'transient') {
      throw new ApiError(refreshed.status, 'Session refresh is temporarily unavailable')
    }
  }
  if (!res.ok || !res.body) {
    let detail: unknown = res.statusText
    try {
      const body = await res.json()
      detail = body?.detail ?? detail
    } catch {
      // no JSON body
    }
    throw new ApiError(res.status, typeof detail === 'string' ? detail : JSON.stringify(detail))
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let sepIndex: number
    // SSE frames are separated by a blank line ("\n\n"); each complete
    // frame in the buffer is parsed and removed, and any trailing partial
    // frame is left for the next chunk to complete.
    while ((sepIndex = buffer.indexOf('\n\n')) !== -1) {
      const frame = buffer.slice(0, sepIndex)
      buffer = buffer.slice(sepIndex + 2)
      const line = frame.split('\n').find((l) => l.startsWith('data: '))
      if (line) onChunk(JSON.parse(line.slice(6)) as ChatStreamChunk)
    }
  }
}
