'use client'

import { FormEvent, useEffect, useRef, useState } from 'react'
import { Check, Download, Pencil, Pin, PinOff, Plus, Search, Trash2, X } from 'lucide-react'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Markdown } from '@/components/ui/markdown'
import { Menu } from '@/components/ui/menu'
import { PageHeader } from '@/components/ui/page-header'
import { Empty } from '@/components/ui/panel'
import {
  type ChatMessage,
  type ChatSession,
  LLM_PROVIDER_LABELS,
  type LlmProviderStatus,
  abortChatMessage,
  createChatSession,
  deleteChatSession,
  downloadChatExport,
  listChatMessages,
  listChatSessions,
  listLlmProviderStatus,
  streamChatMessage,
  updateChatSession,
} from '@/lib/api'
import { providerChoices, titleProblem } from '@/lib/chat-view'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'

// Things the agent has in front of it (src/orchestrator/agents.py, desk_context): today's trades and
// decisions, the latest report, the lessons of recent days and the last study.
const ASK = [
  'How did the desk do today?',
  'Why were the last setups turned down?',
  'What did we learn in the last few days?',
  'What did the latest research study find?',
]

const providerName = (id: string) => (LLM_PROVIDER_LABELS as Record<string, string>)[id] ?? id

let pendingIdCounter = 0

/** Ask the CEO agent about the day. Chats are shared: everyone who signs in sees them. */
export function ChatView() {
  const [sessions, setSessions] = useState<ChatSession[]>([])
  const [sessionsError, setSessionsError] = useState<string | null>(null)
  const [sessionsLoaded, setSessionsLoaded] = useState(false)
  const [search, setSearch] = useState('')
  const [pinnedOnly, setPinnedOnly] = useState(false)
  const [activeId, setActiveId] = useState<string | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [draft, setDraft] = useState('')
  const [streamingText, setStreamingText] = useState<string | null>(null)
  const [streaming, setStreaming] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<ChatSession | null>(null)
  const [providers, setProviders] = useState<LlmProviderStatus[] | null>(null)
  const log = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLTextAreaElement>(null)
  const startedHere = useRef<string | null>(null) // a chat the first message has just opened: nothing to load

  async function reloadSessions() {
    try {
      setSessions(await listChatSessions({ search: search || undefined, pinnedOnly }))
      setSessionsError(null)
      setSessionsLoaded(true)
    } catch (err) {
      setSessionsError(messageOf(err, 'the request failed'))
    }
  }

  useEffect(() => {
    let live = true // a slower answer for an earlier filter is dropped
    listChatSessions({ search: search || undefined, pinnedOnly })
      .then((result) => {
        if (!live) return
        setSessions(result)
        setSessionsError(null)
        setSessionsLoaded(true)
      })
      .catch((err) => {
        if (live) setSessionsError(messageOf(err, 'the request failed'))
      })
    return () => {
      live = false
    }
  }, [search, pinnedOnly])

  // Which providers have a key saved, to mark the ones a chat pinned to them would skip. Only a hint:
  // when it cannot be read, the list is the same without the marks.
  useEffect(() => {
    listLlmProviderStatus().then(setProviders).catch(() => setProviders(null))
  }, [])

  useEffect(() => {
    if (!activeId || startedHere.current === activeId) return // cleared where the conversation is closed
    let live = true // a slower answer for the chat before this one is dropped
    listChatMessages(activeId)
      .then((result) => {
        if (live) setMessages(result)
      })
      .catch((err) => {
        if (!live) return
        setMessages([])
        setError(messageOf(err, 'Could not load this conversation'))
      })
    return () => {
      live = false
    }
  }, [activeId])

  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight, behavior: 'smooth' })
  }, [messages, streamingText])

  function open(id: string | null) {
    setError(null)
    setMessages([])
    setActiveId(id)
  }

  async function newChat() {
    try {
      const session = await createChatSession({})
      await reloadSessions()
      open(session.id)
      box.current?.focus()
    } catch (err) {
      setError(messageOf(err, 'Could not start a new chat'))
    }
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const text = draft.trim()
    if (!text || streaming) return

    let sessionId = activeId
    if (!sessionId) {
      try {
        const session = await createChatSession({ title: text.slice(0, 60) })
        await reloadSessions()
        startedHere.current = session.id
        setActiveId(session.id)
        sessionId = session.id
      } catch (err) {
        setError(messageOf(err, 'Could not start a new chat'))
        return
      }
    }

    setDraft('')
    setMessages((prev) => [
      ...prev,
      { id: `pending-${pendingIdCounter++}`, session_id: sessionId!, role: 'user', content: text, provider: null, aborted: false, created_at: new Date().toISOString() },
    ])
    setStreaming(true)
    setStreamingText('')
    setError(null)
    try {
      await streamChatMessage(sessionId, text, (chunk) => {
        setStreamingText((prev) => (prev ?? '') + chunk.text)
      })
    } catch (err) {
      setError(messageOf(err, 'The message was not sent. Try again.'))
    } finally {
      setStreaming(false)
      setStreamingText(null)
      startedHere.current = null
      try {
        setMessages(await listChatMessages(sessionId))
      } catch {
        // The chat may have been deleted in another tab: what is on screen stays.
      }
      void reloadSessions()
    }
  }

  async function stop() {
    if (!activeId) return
    try {
      await abortChatMessage(activeId)
    } catch (err) {
      setError(messageOf(err, 'Could not stop the reply'))
    }
  }

  async function togglePin(session: ChatSession) {
    try {
      await updateChatSession(session.id, { pinned: !session.pinned })
    } catch (err) {
      setError(messageOf(err, 'Could not pin or unpin that chat'))
    }
    void reloadSessions()
  }

  // Confirmed in the dialog, which reports a failure by the error this throws.
  async function confirmDelete(session: ChatSession) {
    await deleteChatSession(session.id)
    if (activeId === session.id) open(null)
    await reloadSessions()
  }

  async function switchModel(session: ChatSession, value: string) {
    setError(null)
    try {
      await updateChatSession(session.id, value === '' ? { clear_model: true } : { model: value })
    } catch (err) {
      setError(messageOf(err, 'Could not change which model answers'))
    }
    await reloadSessions()
  }

  const active = sessions.find((s) => s.id === activeId) ?? null

  return (
    <div className="view">
      <PageHeader title="Chat">Ask the CEO agent about the day, a trade or a study. It answers in words and cannot place a trade.</PageHeader>

      <div className="chat">
        <section className="panel chat-list" aria-label="Your chats">
          <button type="button" onClick={() => void newChat()} className="btn btn-primary"><Plus aria-hidden="true" /> New chat</button>
          <label className="find">
            <Search aria-hidden="true" />
            <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a chat" aria-label="Find a chat" />
          </label>
          <label className="check"><input type="checkbox" checked={pinnedOnly} onChange={(e) => setPinnedOnly(e.target.checked)} /> Pinned only</label>
          {sessionsError && <ErrorNotice message={`Could not load your chats: ${sessionsError}`} onRetry={() => void reloadSessions()} />}
          {!sessionsError && sessionsLoaded && sessions.length === 0 && <Empty>{search || pinnedOnly ? 'No chat matches that.' : 'No chats yet.'}</Empty>}
          <ul>
            {sessions.map((s) => (
              <li key={s.id} className="chat-row" data-open={activeId === s.id || undefined}>
                <button type="button" aria-current={activeId === s.id || undefined} onClick={() => open(s.id)}>
                  <b>{s.title}</b>
                  <small>{momentShort(s.updated_at)}{s.model && `, ${providerName(s.model)}`}</small>
                </button>
                <button type="button" className="icon-btn" data-kept={s.pinned || undefined} onClick={() => void togglePin(s)} aria-label={s.pinned ? 'Unpin this chat' : 'Pin this chat'} title={s.pinned ? 'Unpin this chat' : 'Pin this chat'}>
                  {s.pinned ? <PinOff aria-hidden="true" /> : <Pin aria-hidden="true" />}
                </button>
                <button type="button" className="icon-btn" onClick={() => setDeleting(s)} aria-label="Delete this chat" title="Delete this chat"><Trash2 aria-hidden="true" /></button>
              </li>
            ))}
          </ul>
        </section>

        <section className="panel chat-main" aria-label="This chat">
          {active ? (
            <ChatHead key={active.id} session={active} providers={providers} onModel={(value) => void switchModel(active, value)} onRenamed={reloadSessions} onError={setError} />
          ) : (
            <h2>New chat</h2>
          )}

          <div ref={log} role="log" aria-label="Conversation" aria-live="polite" aria-relevant="additions text" aria-busy={streaming} tabIndex={0} className="chat-log">
            {messages.length === 0 && streamingText === null && (
              <div className="chat-start">
                <p>Nothing asked yet. Some places to start:</p>
                <ul>
                  {ASK.map((q) => (
                    <li key={q}><button type="button" className="btn btn-small" onClick={() => { setDraft(q); box.current?.focus() }}>{q}</button></li>
                  ))}
                </ul>
              </div>
            )}
            {messages.map((m) => (
              <article key={m.id} className={m.role === 'user' ? 'said said-you' : 'said'}>
                {m.role === 'user' ? <p>{m.content}</p> : <Markdown keepLines firstHeading={3} source={m.content} />}
                {m.role !== 'user' && <small>{m.aborted ? 'Stopped before the end. ' : ''}{m.provider ? `${providerName(m.provider)}, ` : ''}{momentShort(m.created_at)}</small>}
              </article>
            ))}
            {streamingText !== null && (
              <article className="said">
                {streamingText === '' ? <p className="quiet">Thinking…</p> : <Markdown keepLines firstHeading={3} source={streamingText} />}
              </article>
            )}
          </div>

          {error && <ErrorNotice message={error} />}

          <form onSubmit={(event) => void send(event)} className="chat-box">
            <textarea
              ref={box}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  e.currentTarget.form?.requestSubmit()
                }
              }}
              placeholder="Ask about today, a trade or a decision"
              aria-label="Message"
              rows={2}
              className="ui-input"
            />
            {streaming ? <button type="button" onClick={() => void stop()} className="btn btn-danger">Stop</button> : <button type="submit" disabled={!draft.trim()} className="btn btn-primary">Send</button>}
          </form>
        </section>
      </div>

      {deleting && (
        <ConfirmDialog
          title="Delete this chat?"
          description={`“${deleting.title}” and every message in it are deleted, for everyone who can see chats. This cannot be undone: save a copy first if you want one.`}
          tone="danger"
          confirmLabel="Delete"
          busyLabel="Deleting…"
          onConfirm={() => confirmDelete(deleting)}
          onClose={() => setDeleting(null)}
        />
      )}
    </div>
  )
}

/** The open chat's title, which can be changed in place, the model that answers it, and a copy to keep. */
function ChatHead({ session, providers, onModel, onRenamed, onError }: {
  session: ChatSession
  providers: LlmProviderStatus[] | null
  onModel: (value: string) => void
  onRenamed: () => Promise<void>
  onError: (message: string | null) => void
}) {
  const [title, setTitle] = useState<string | null>(null) // null: not being renamed
  const problem = title === null ? null : titleProblem(title)

  async function rename(event: FormEvent) {
    event.preventDefault()
    if (title === null || problem) return
    try {
      await updateChatSession(session.id, { title: title.trim() })
      await onRenamed()
      setTitle(null)
    } catch (err) {
      onError(messageOf(err, 'Could not rename that chat'))
    }
  }

  async function save(format: 'markdown' | 'json') {
    onError(null)
    try {
      await downloadChatExport(session.id, format)
    } catch (err) {
      onError(messageOf(err, 'Could not save a copy of that chat'))
    }
  }

  return (
    <header className="chat-head">
      <div>
        {title === null ? (
          <h2>
            {session.title}
            <button type="button" className="icon-btn" onClick={() => setTitle(session.title)} aria-label="Rename this chat" title="Rename this chat"><Pencil aria-hidden="true" /></button>
          </h2>
        ) : (
          <form onSubmit={(event) => void rename(event)}>
            <input autoFocus className="ui-input" aria-label="Chat title" value={title} onChange={(e) => setTitle(e.target.value)} onKeyDown={(e) => { if (e.key === 'Escape') setTitle(null) }} />
            <button type="submit" className="icon-btn" disabled={problem !== null} aria-label="Save title" title="Save title"><Check aria-hidden="true" /></button>
            <button type="button" className="icon-btn" onClick={() => setTitle(null)} aria-label="Cancel rename" title="Cancel rename"><X aria-hidden="true" /></button>
          </form>
        )}
        {problem && <p role="alert" className="down">{problem}</p>}
        <p className="note">Started by {session.created_by}, {momentShort(session.created_at)}</p>
      </div>
      <div className="chat-tools">
        <label>Answer with
          <select className="field-box" value={session.model ?? ''} onChange={(e) => onModel(e.target.value)}>
            {providerChoices(providers).map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
          </select>
        </label>
        <Menu label="Save a copy" title="Save a copy" button={<Download aria-hidden="true" />}>
          {(close) => (
            <>
              <button type="button" className="menu-item" onClick={() => { close(); void save('markdown') }}>As a document</button>
              <button type="button" className="menu-item" onClick={() => { close(); void save('json') }}>As JSON</button>
            </>
          )}
        </Menu>
      </div>
    </header>
  )
}
