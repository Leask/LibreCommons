'use client'

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { useRouter, useSearchParams } from 'next/navigation'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Avatar } from '@/components/ui/avatar'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
import ReactMarkdown from 'react-markdown'

type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
}

type SessionItem = {
  id: string
  name: string
  touched_at: number
}

type A2APart = {
  kind: 'text'
  text: string
}

type A2AResponse = {
  id: string
  jsonrpc: string
  result: {
    kind: 'message'
    messageId: string
    parts: A2APart[]
    role: 'agent'
  }
}

interface GlobalWithCrypto {
  crypto?: {
    randomUUID?: () => string
    getRandomValues?: (array: Uint8Array) => Uint8Array
  }
}

function createId(): string {
  const g = (typeof globalThis !== 'undefined' ? (globalThis as unknown as GlobalWithCrypto) : {})
  try {
    if (g.crypto && typeof g.crypto.randomUUID === 'function') {
      return g.crypto.randomUUID()
    }
    if (g.crypto && typeof g.crypto.getRandomValues === 'function') {
      const buf = new Uint8Array(16)
      g.crypto.getRandomValues(buf)
      // RFC4122 v4 variant
      buf[6] = (buf[6] & 0x0f) | 0x40
      buf[8] = (buf[8] & 0x3f) | 0x80
      const toHex = (n: number) => n.toString(16).padStart(2, '0')
      const b = Array.from(buf, toHex).join('')
      return `${b.substring(0, 8)}-${b.substring(8, 12)}-${b.substring(12, 16)}-${b.substring(16, 20)}-${b.substring(20)}`
    }
  } catch { }
  return `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

// Update or set topic in URL hash as #topic=...
function setTopicHashInUrl(topic: string | null | undefined) {
  try {
    const url = new URL(window.location.href)
    const currentHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash
    const hashParams = new URLSearchParams(currentHash)
    if (topic && topic.trim()) {
      hashParams.set('topic', topic.trim())
    } else {
      hashParams.delete('topic')
    }
    const newHash = hashParams.toString()
    const newUrl = url.pathname + url.search + (newHash ? '#' + newHash : '')
    window.history.replaceState(null, '', newUrl)
  } catch { }
}

// Update or set targeted message id in URL hash as #mid=...
function setMidHashInUrl(messageId: string | null | undefined) {
  try {
    const url = new URL(window.location.href)
    const currentHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash
    const hashParams = new URLSearchParams(currentHash)
    if (messageId && messageId.trim()) {
      hashParams.set('mid', messageId.trim())
    } else {
      hashParams.delete('mid')
    }
    const newHash = hashParams.toString()
    const newUrl = url.pathname + url.search + (newHash ? '#' + newHash : '')
    window.history.replaceState(null, '', newUrl)
    console.log('[mid] setMidHashInUrl', { messageId, newUrl })
    // Nudge scroll logic in case hash changed after render
    try {
      window.dispatchEvent(new Event('mid-scroll-request'))
    } catch { }
  } catch { }
}

function getMidFromUrl(): string | null {
  try {
    const url = new URL(window.location.href)
    const hash = url.hash.startsWith('#') ? url.hash.slice(1) : ''
    const hashParams = new URLSearchParams(hash)
    const mid = hashParams.get('mid')
    const val = mid && mid.trim() ? mid.trim() : null
    console.log('[mid] getMidFromUrl', { hash, mid: val })
    return val
  } catch {
    return null
  }
}

// Extract paper hash from markdown content
function extractPaperHash(content: string): string | null {
  // Look for Hash: xxxxxxxxxxxxxxxxxxxxxxxxxxxxx pattern in the content
  // Allow for spaces around the colon and flexible whitespace
  // Match alphanumeric characters (including lowercase letters)
  const hashMatch = content.match(/Hash\s*:\s*([a-fA-F0-9]+)/i);
  if (!hashMatch) return null;

  return hashMatch[1];
}

// Extract topic from "Change topic to:" format
function extractTopicFromContent(content: string): string | null {
  // Look for "Change topic to: topic" pattern
  const topicMatch = content.match(/Change topic to:\s*([^\n\r]+)/i);
  if (!topicMatch) return null;

  return topicMatch[1].trim();
}

// SessionList component
const SessionList = observer(function SessionList({
  sessions,
  currentSessionId,
  onSessionSelect,
  onNewSession,
  onDeleteSession
}: {
  sessions: SessionItem[],
  currentSessionId: string | null,
  onSessionSelect: (sessionId: string) => void,
  onNewSession: () => void,
  onDeleteSession: (sessionId: string) => void
}) {
  return (
    <div className="w-64 bg-card/50 backdrop-blur-sm border-r border-cyan-500/20 p-4 flex flex-col rounded-2xl">
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-semibold text-cyan-100">Sessions</h3>
        <Button
          onClick={ onNewSession }
          size="sm"
          className="bg-cyan-500/20 hover:bg-cyan-500/30 text-cyan-300 border-cyan-400/30 rounded-xl px-3"
        >
          <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={ 2 } d="M12 4v16m8-8H4" />
          </svg>
        </Button>
      </div>

      <div className="flex-1 overflow-y-auto space-y-2">
        { sessions.length === 0 ? (
          <div className="text-sm text-muted-foreground text-center py-4">
            No sessions yet
          </div>
        ) : (
          sessions.map((session) => (
            <div
              key={ session.id }
              className={ `group relative p-3 rounded-xl cursor-pointer transition-all duration-200 ${currentSessionId === session.id
                ? 'bg-cyan-500/20 border border-cyan-400/50 text-cyan-100'
                : 'bg-card/30 hover:bg-card/50 text-muted-foreground hover:text-foreground border border-transparent hover:border-cyan-400/30'
                }` }
            >
              <div onClick={ () => onSessionSelect(session.id) }>
                <div
                  className="font-medium text-sm truncate pr-8"
                  title={ session.name || `Session ${session.id.slice(0, 8)}` }
                >
                  { session.name || `Session ${session.id.slice(0, 8)}` }
                </div>
                <div className="text-xs opacity-70 mt-1">
                  { new Date(session.touched_at).toLocaleString() }
                </div>
              </div>

              {/* Delete button - only show on hover */ }
              <button
                onClick={ (e) => {
                  e.stopPropagation()
                  onDeleteSession(session.id)
                } }
                className="absolute top-2 right-2 opacity-0 group-hover:opacity-100 transition-opacity duration-200 p-1 rounded-lg hover:bg-red-500/20 text-red-400 hover:text-red-300"
                title="Delete session"
              >
                <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={ 2 } d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                </svg>
              </button>
            </div>
          ))
        ) }
      </div>
    </div>
  )
})

// MessageList component - using MobX observer instead of React.memo
const MessageList = observer(function MessageList({
  messages,
  endRef,
  scrollContainerRef,
  onTopicUpdate
}: {
  messages: ChatMessage[],
  endRef: React.RefObject<HTMLDivElement>,
  scrollContainerRef: React.RefObject<HTMLDivElement>,
  onTopicUpdate?: (topic: string) => void
}) {
  return (
    <div ref={ scrollContainerRef } className="flex-1 overflow-y-auto pr-2">
      <div className="space-y-4">
        { messages.map((m, idx) => (
          <div id={ `msg-${idx + 1}` } key={ m.id } className={ `flex gap-3 ${m.role === 'user' ? 'flex-row-reverse' : 'flex-row'}` }>
            {/* Avatar */ }
            <div
              className={ `flex-shrink-0 cursor-pointer` }
              onClick={ () => { setMidHashInUrl(String(idx + 1)) } }
              title="Copy link to this message"
            >
              <Avatar
                variant={ m.role === 'user' ? 'user' : 'agent' }
                size="md"
                className={ m.role === 'user' ? 'shadow-lg shadow-orange-500/20' : 'shadow-lg shadow-cyan-500/20' }
              />
            </div>

            {/* Message bubble */ }
            <div className={ `flex flex-col max-w-[75%] ${m.role === 'user' ? 'items-end' : 'items-start'}` }>
              <div className={ `
                px-4 py-3 rounded-2xl shadow-lg backdrop-blur-sm border
                ${m.role === 'user'
                  ? 'bg-gradient-to-br from-orange-500/20 to-pink-500/20 text-orange-100 border-orange-400/30 shadow-orange-500/10'
                  : 'bg-gradient-to-br from-cyan-500/20 to-blue-500/20 text-cyan-100 border-cyan-400/30 shadow-cyan-500/10'
                }
              ` }>
                { m.role === 'assistant' ? (
                  m.content === 'Processing...' ? (
                    <div className="flex items-center gap-2">
                      <div className="flex space-x-1">
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce"></div>
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.1s' } }></div>
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.2s' } }></div>
                      </div>
                      <span className="text-sm text-cyan-100">Processing...</span>
                    </div>
                  ) : (
                    <div className="prose prose-sm max-w-none prose-headings:text-cyan-100 prose-p:text-cyan-100 prose-strong:text-cyan-50 prose-code:text-cyan-200 prose-code:bg-cyan-900/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-cyan-900/30 prose-pre:text-cyan-100 prose-pre:border prose-pre:border-cyan-400/20 prose-blockquote:text-cyan-200 prose-blockquote:border-l-cyan-400/50 prose-a:text-cyan-300 prose-a:no-underline hover:prose-a:underline prose-ul:text-cyan-100 prose-ol:text-cyan-100 prose-li:text-cyan-100 prose-ul:marker:text-cyan-300 prose-ol:marker:text-cyan-300">
                      <ReactMarkdown
                        components={ {
                          a: ({ href, children, ...props }) => (
                            <a href={ href } target="_blank" rel="noopener noreferrer" { ...props }>
                              { children }
                            </a>
                          ),
                          p: ({ children, ...props }) => {
                            const text = Array.isArray(children)
                              ? (children as unknown[]).join('')
                              : ((children as unknown as string | undefined)?.toString() || '')

                            // Check for topic change
                            const topic = extractTopicFromContent(text)
                            if (topic && onTopicUpdate) {
                              onTopicUpdate(topic)
                              // Don't render this paragraph if it's a topic change
                              return null
                            }

                            // Check for paper hash
                            const hash = extractPaperHash(text)
                            if (text.includes('Hash:') && hash) {
                              return (
                                <div>
                                  <ScrollableThumbnails
                                    hash={ hash }
                                    paperTitle={ 'Paper Preview' }
                                    maxThumbnails={ 8 }
                                  />
                                </div>
                              )
                            }
                            return <p { ...props }>{ children }</p>
                          },
                          li: ({ children, ...props }) => {
                            const text = Array.isArray(children)
                              ? (children as unknown[]).join('')
                              : ((children as unknown as string | undefined)?.toString() || '')
                            const hash = extractPaperHash(text)
                            if (text.includes('Hash:') && hash) {
                              const ThumbnailWrapper = () => {
                                const [hasThumbnails, setHasThumbnails] = useState<boolean | null>(null)
                                useEffect(() => {
                                  const thumbnailUrl = `https://s3.jhuo.ca/testing-01/arxiv_thumbs/${hash.substring(0, 2)}/${hash}/thumbnail_page_01.jpg`
                                  const firstThumbnail = new window.Image()
                                  firstThumbnail.onload = () => {
                                    if (
                                      firstThumbnail.naturalWidth > 10 &&
                                      firstThumbnail.naturalHeight > 10
                                    ) {
                                      setHasThumbnails(true)
                                    } else {
                                      setHasThumbnails(false)
                                    }
                                  }
                                  firstThumbnail.onerror = () => setHasThumbnails(false)
                                  firstThumbnail.src = thumbnailUrl
                                  return () => {
                                    firstThumbnail.onload = null
                                    firstThumbnail.onerror = null
                                  }
                                }, [])
                                if (hasThumbnails === false) return null
                                if (hasThumbnails === null) {
                                  return (
                                    <div className="flex justify-center py-1">
                                      <div className="w-3 h-3 border border-cyan-400 border-t-transparent rounded-full animate-spin" />
                                    </div>
                                  )
                                }
                                return (
                                  <ScrollableThumbnails
                                    hash={ hash }
                                    paperTitle={ 'Paper Preview' }
                                    maxThumbnails={ 8 }
                                  />
                                )
                              }
                              return <ThumbnailWrapper />
                            }
                            return <li { ...props }>{ children }</li>
                          },
                        } }
                      >
                        { m.content }
                      </ReactMarkdown>
                    </div>
                  )
                ) : (
                  <div className="whitespace-pre-wrap text-orange-100">
                    { m.content }
                  </div>
                ) }
              </div>

              {/* Timestamp */ }
              <div className={ `text-xs text-muted-foreground mt-1 ${m.role === 'user' ? 'text-right' : 'text-left'}` }>
                { new Date().toLocaleTimeString() }
              </div>
            </div>
          </div>
        )) }
      </div>

      {/* Scroll anchor - outside space-y wrapper to avoid margins */ }
      <div ref={ endRef } className="m-0 p-0 h-0" />
    </div >
  );
});

export default observer(function AgentClient() {
  const router = useRouter()
  const searchParams = useSearchParams()

  const store = useLocalObservable(() => ({
    messages: [] as ChatMessage[],
    input: '',
    loading: false,
    sessionId: null as string | null,
    sessions: [] as SessionItem[],
  }))

  // Validate UUID format
  const isValidUuid = (uuid: string): boolean => {
    const uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
    return uuidRegex.test(uuid)
  }

  // Generate UUID helper
  const generateUuid = (): string => {
    const cryptoObj = (globalThis as { crypto?: Crypto }).crypto
    if (cryptoObj?.randomUUID) return cryptoObj.randomUUID()
    if (cryptoObj?.getRandomValues) {
      const bytes = new Uint8Array(16)
      cryptoObj.getRandomValues(bytes)
      bytes[6] = (bytes[6] & 0x0f) | 0x40
      bytes[8] = (bytes[8] & 0x3f) | 0x80
      const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = (Math.random() * 16) | 0
      const v = c === 'x' ? r : (r & 0x3) | 0x8
      return v.toString(16)
    })
  }

  // Session management functions
  const loadSessions = (): SessionItem[] => {
    try {
      const stored = localStorage.getItem('agent-sessions')
      if (!stored) return []
      const sessions = JSON.parse(stored) as SessionItem[]
      // Sort by touched_at descending (most recent first)
      return sessions.sort((a, b) => b.touched_at - a.touched_at)
    } catch {
      return []
    }
  }

  const saveSessions = (sessions: SessionItem[]) => {
    try {
      localStorage.setItem('agent-sessions', JSON.stringify(sessions))
    } catch {
      // Ignore storage errors
    }
  }

  const addOrUpdateSession = useCallback((sessionId: string, name?: string) => {
    const now = Date.now()
    const existingIndex = store.sessions.findIndex(s => s.id === sessionId)

    if (existingIndex >= 0) {
      // Update existing session
      store.sessions[existingIndex].touched_at = now
      if (name) {
        store.sessions[existingIndex].name = name
      }
    } else {
      // Add new session
      const newSession: SessionItem = {
        id: sessionId,
        name: name || '',
        touched_at: now
      }
      store.sessions.unshift(newSession)
    }

    // Keep only last 50 sessions
    if (store.sessions.length > 50) {
      store.sessions = store.sessions.slice(0, 50)
    }

    // Sort by touched_at descending
    store.sessions.sort((a, b) => b.touched_at - a.touched_at)
    saveSessions(store.sessions)
  }, [store])

  // Initialize sessions from localStorage
  useEffect(() => {
    store.sessions = loadSessions()
  }, [store])

  // Unified session handling: load session and restore chat history
  const loadSession = useCallback(async (sessionId: string) => {
    if (!isValidUuid(sessionId)) return

    // Set session ID and add to session list
    store.sessionId = sessionId
    addOrUpdateSession(sessionId)

    // Clear current messages
    store.messages = []

    // Try to restore chat history from server
    try {
      const resp = await fetch(`/api/session/${sessionId}`)
      if (resp.ok) {
        const data = (await resp.json()) as {
          session?: { session_id?: string, topic?: string }
          history?: Array<{ user_message?: string; agent_message?: string }>
        }
        const history = Array.isArray(data.history) ? data.history : []

        // Restore messages from history
        const restored: ChatMessage[] = []
        for (const h of history) {
          const u = (h.user_message || '').trim()
          const a = (h.agent_message || '').trim()
          if (u) restored.push({ id: createId(), role: 'user', content: u })
          if (a) restored.push({ id: createId(), role: 'assistant', content: a })
        }
        store.messages = restored

        // If server returned a topic, reflect it in hash
        if (typeof data.session?.topic === 'string' && data.session.topic) {
          setTopicHashInUrl(data.session.topic)
        }
      }
    } catch {
      // Ignore restore errors, session will start empty
    }
  }, [store, addOrUpdateSession])

  const selectSession = (sessionId: string) => {
    // Use unified session loading logic
    loadSession(sessionId)

    // Clear input and loading state
    store.input = ''
    store.loading = false

    // Update URL
    const url = new URL(window.location.href)
    url.searchParams.set('sid', sessionId)
    router.replace(url.pathname + url.search, { scroll: false })
    // Keep existing topic hash (no change here)
  }

  const deleteSession = useCallback((sessionId: string) => {
    // Remove from sessions list
    store.sessions = store.sessions.filter(s => s.id !== sessionId)
    saveSessions(store.sessions)

    // If this was the current session, select the most recently used one or create new
    if (store.sessionId === sessionId) {
      // Find the most recently used session (excluding the deleted one)
      const remainingSessions = store.sessions.filter(s => s.id !== sessionId)
      const mostRecentSession = remainingSessions.length > 0
        ? remainingSessions[0] // Sessions are already sorted by touched_at descending
        : null

      if (mostRecentSession) {
        // Select the most recently used session
        loadSession(mostRecentSession.id)

        // Clear input and loading state
        store.input = ''
        store.loading = false

        // Update URL
        const url = new URL(window.location.href)
        url.searchParams.set('sid', mostRecentSession.id)
        router.replace(url.pathname + url.search, { scroll: false })
      } else {
        // No recent sessions, create a new one
        const newSessionId = generateUuid()
        loadSession(newSessionId)

        // Clear input and loading state
        store.input = ''
        store.loading = false

        // Update URL
        const url = new URL(window.location.href)
        url.searchParams.set('sid', newSessionId)
        router.replace(url.pathname + url.search, { scroll: false })
        // Clear topic hash when creating a brand new session
        setTopicHashInUrl('')
      }
    }
  }, [store, router, loadSession])

  // Initialize session ID from URL or generate new one
  useEffect(() => {
    const urlSessionId = searchParams.get('sid')
    if (urlSessionId && isValidUuid(urlSessionId)) {
      // Use URL session ID
      loadSession(urlSessionId)
    } else if (!store.sessionId) {
      // Generate new UUID if no valid session ID from URL
      const newSessionId = generateUuid()
      loadSession(newSessionId)
      // Update URL with new session ID
      const url = new URL(window.location.href)
      url.searchParams.set('sid', newSessionId)
      router.replace(url.pathname + url.search, { scroll: false })
    }
  }, [searchParams, store, router, loadSession])

  // Update URL when session ID changes
  useEffect(() => {
    if (store.sessionId) {
      const url = new URL(window.location.href)
      const currentSid = url.searchParams.get('sid')
      if (currentSid !== store.sessionId) {
        url.searchParams.set('sid', store.sessionId)
        router.replace(url.pathname + url.search, { scroll: false })
      }
    }
  }, [store.sessionId, router])

  const endRef = useRef<HTMLDivElement | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  const midScrollAttemptRef = useRef<number>(0)
  const midScrolledRef = useRef<boolean>(false)

  // Hard-align to bottom now and after content settles; no smooth to avoid drift
  const scrollToBottom = () => {
    const container = scrollContainerRef.current
    if (!container) return
    const hardAlign = () => {
      container.scrollTop = container.scrollHeight
    }
    // Align on next frame
    requestAnimationFrame(hardAlign)
    // Align again after late layout (images/fonts)
    setTimeout(hardAlign, 200)
  }

  // Try to scroll to #mid target, with retries until element exists
  const attemptScrollToMid = useCallback((): boolean => {
    try {
      const mid = getMidFromUrl()
      if (!mid) return false
      const el = document.getElementById(`msg-${mid}`)
      if (el) {
        el.scrollIntoView({ block: 'start', behavior: 'auto' })
        midScrolledRef.current = true
        console.log('[mid] scrolled to element', { mid, attempt: midScrollAttemptRef.current })
        return true
      }
      if (midScrollAttemptRef.current < 20) { // retry up to ~1s (20 * 50ms)
        midScrollAttemptRef.current += 1
        console.log('[mid] target not found, retrying...', { mid, attempt: midScrollAttemptRef.current })
        setTimeout(() => {
          attemptScrollToMid()
        }, 50)
      }
    } catch { }
    return false
  }, [])

  // Listen for mid-scroll requests (e.g., when hash changes after initial render)
  useEffect(() => {
    const handler = () => {
      if (!midScrolledRef.current) {
        attemptScrollToMid()
      }
    }
    window.addEventListener('mid-scroll-request', handler)
    return () => window.removeEventListener('mid-scroll-request', handler)
  }, [attemptScrollToMid])

  // Scroll with delay to ensure DOM is fully updated
  const scrollToBottomWithDelay = useCallback((delay: number = 100) => {
    setTimeout(() => {
      requestAnimationFrame(() => {
        scrollToBottom()
      })
    }, delay)
  }, [])

  // Auto-scroll when messages change (new message or expanded content)
  useLayoutEffect(() => {
    if (store.messages.length > 0) {
      // Decide behavior based on presence of #mid
      try {
        const mid = getMidFromUrl()
        if (mid) {
          // If URL hash targets a specific message id, scroll to it (with retries) once
          if (!midScrolledRef.current) {
            console.debug('[mid] messages updated, attempting mid scroll', { messages: store.messages.length, mid })
            console.log('[mid] messages updated, attempting mid scroll', { messages: store.messages.length, mid })
            const didScroll = attemptScrollToMid()
            if (!didScroll) {
              // Wait for retries to handle scrolling; skip bottom scroll for now
              console.log('[mid] first attempt failed, will retry and skip bottom scroll for now')
              return
            }
          }
          // If already scrolled to mid, do nothing further
          console.log('[mid] already scrolled to mid, skipping bottom scroll')
          return
        }
      } catch { }

      const lastMessage = store.messages[store.messages.length - 1]
      const delay = lastMessage?.role === 'assistant' && lastMessage.content !== 'Processing...'
        ? 200 // longer delay for expanded assistant content
        : 100 // standard delay for new messages
      console.log('[mid] no mid in url, scrolling to bottom', { messages: store.messages.length, delay })
      scrollToBottomWithDelay(delay)
    }
  }, [store.messages.length, store.messages, scrollToBottomWithDelay, attemptScrollToMid])

  // On mount, if hash already has mid, kick off an early scroll attempt before messages
  useEffect(() => {
    const mid = getMidFromUrl()
    if (mid) {
      setTimeout(() => {
        if (!midScrolledRef.current) attemptScrollToMid()
      }, 0)
    }
  }, [attemptScrollToMid])

  // Auto-scroll during streaming updates of assistant message
  const lastMessage = store.messages[store.messages.length - 1]
  const lastMessageContent = lastMessage?.content
  useLayoutEffect(() => {
    if (store.messages.length > 0 && lastMessage?.role === 'assistant') {
      // If a mid anchor is active, do not auto-scroll on streaming
      try {
        const mid = getMidFromUrl()
        if (mid || midScrolledRef.current) return
      } catch { }
      // Short delay for frequent streaming chunks
      scrollToBottomWithDelay(50)
    }
  }, [lastMessageContent, lastMessage?.role, store.messages.length, scrollToBottomWithDelay])

  const startNewConversation = () => {
    // Generate new session ID and use unified loading logic
    const newSessionId = generateUuid()
    loadSession(newSessionId)

    // Clear input and loading state
    store.input = ''
    store.loading = false

    // Update URL with new session ID
    const url = new URL(window.location.href)
    url.searchParams.set('sid', newSessionId)
    router.replace(url.pathname + url.search, { scroll: false })
  }

  // Handle topic update from assistant messages
  const handleTopicUpdate = useCallback((topic: string) => {
    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, topic)
      // Reflect topic in URL hash
      setTopicHashInUrl(topic)
    }
  }, [store.sessionId, addOrUpdateSession])

  const send = async () => {
    const text = store.input.trim()
    if (!text || store.loading) return
    const userMsg: ChatMessage = { id: createId(), role: 'user', content: text }
    store.messages.push(userMsg)
    store.input = ''
    store.loading = true

    // Update session touched_at when sending message
    if (store.sessionId) {
      addOrUpdateSession(store.sessionId)
    }

    // Create assistant message placeholder for streaming
    const assistantMsg: ChatMessage = {
      id: createId(),
      role: 'assistant',
      content: 'Processing...',
    }
    store.messages.push(assistantMsg)
    const assistantIndex = store.messages.length - 1

    try {
      // Build full JSON-RPC body per A2A spec
      const jsonrpcRequest = {
        jsonrpc: '2.0',
        method: 'message/send',
        params: {
          message: {
            kind: 'message',
            role: 'user',
            parts: [{ kind: 'text', text }],
            message_id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
            context_id: store.sessionId,
          },
          configuration: {
            blocking: false,
            accepted_output_modes: ['text/plain', 'application/json', 'text/markdown'],
          },
        },
        id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
      }

      // Call a2a endpoint via our API route (transparent proxy)
      const resp = await fetch('/api/agent/a2a', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(jsonrpcRequest),
      })

      if (!resp.ok) {
        const err = (await resp.json().catch(() => ({}))) as { error?: string }
        throw new Error(err.error || `Request failed: ${resp.status}`)
      }

      // Check if response is streaming
      const contentType = resp.headers.get('content-type')
      if (contentType?.includes('text/event-stream') || contentType?.includes('application/x-ndjson')) {
        // Handle streaming response
        const reader = resp.body?.getReader()
        if (!reader) {
          throw new Error('No response body')
        }

        const decoder = new TextDecoder()
        let buffer = ''

        try {
          while (true) {
            const { done, value } = await reader.read()
            if (done) break

            buffer += decoder.decode(value, { stream: true })
            const lines = buffer.split('\n')
            buffer = lines.pop() || '' // Keep incomplete line in buffer

            for (const line of lines) {
              const trimmedLine = line.trim()
              if (!trimmedLine) continue


              // Handle different streaming formats
              if (trimmedLine.startsWith('data: ')) {
                // Server-Sent Events format
                const data = trimmedLine.slice(6)
                if (data === '[DONE]') break

                // Skip empty data lines
                if (!data) continue

                try {
                  const parsed = JSON.parse(data)

                  // Handle A2A JSON-RPC response format
                  if (parsed.result?.parts) {
                    const textParts = parsed.result.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                  // Handle direct text response
                  else if (parsed.text) {
                    store.messages[assistantIndex].content += parsed.text
                  }
                  // Handle A2A streaming format with nested result
                  else if (parsed.result?.message?.parts) {
                    const textParts = parsed.result.message.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                } catch (error) {
                  console.warn('Failed to parse SSE data:', data, 'Error:', error)
                  // If it's not valid JSON, treat as plain text
                  if (data && typeof data === 'string') {
                    store.messages[assistantIndex].content += data
                  }
                }
              } else if (trimmedLine.startsWith('{')) {
                // JSON Lines format
                try {
                  const parsed = JSON.parse(trimmedLine)

                  // Handle A2A JSON-RPC response format
                  if (parsed.result?.parts) {
                    const textParts = parsed.result.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                  // Handle direct text response
                  else if (parsed.text) {
                    store.messages[assistantIndex].content += parsed.text
                  }
                  // Handle A2A streaming format with nested result
                  else if (parsed.result?.message?.parts) {
                    const textParts = parsed.result.message.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                } catch (error) {
                  console.warn('Failed to parse JSON line:', trimmedLine, 'Error:', error)
                }
              }
            }
          }
        } finally {
          reader.releaseLock()
        }
      } else {
        // Handle non-streaming JSON response
        const responseData = await resp.json() as A2AResponse

        if (responseData.result && responseData.result.parts) {
          // Extract text content from A2A response
          const textParts = responseData.result.parts
            .filter((part: A2APart) => part.kind === 'text')
            .map((part: A2APart) => part.text)
            .join('')

          store.messages[assistantIndex].content = textParts || 'No response received'
        } else {
          store.messages[assistantIndex].content = 'No response received'
        }
      }

    } catch (e) {
      store.messages[assistantIndex].content = e instanceof Error ? e.message : 'Unknown error'
    } finally {
      store.loading = false
    }
  }

  return (
    <div className="flex h-[70vh] gap-4">
      {/* Session List Sidebar */ }
      <SessionList
        sessions={ store.sessions }
        currentSessionId={ store.sessionId }
        onSessionSelect={ selectSession }
        onNewSession={ startNewConversation }
        onDeleteSession={ deleteSession }
      />

      {/* Main Chat Area */ }
      <div className="flex-1 relative">
        {/* Sci-fi background effects */ }
        <div className="absolute inset-0 bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 rounded-2xl opacity-20"></div>
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top_right,_var(--tw-gradient-stops))] from-cyan-500/20 via-transparent to-transparent rounded-2xl"></div>
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_bottom_left,_var(--tw-gradient-stops))] from-purple-500/20 via-transparent to-transparent rounded-2xl"></div>

        {/* Animated grid pattern */ }
        <div className="absolute inset-0 opacity-10">
          <div className="absolute inset-0 bg-[linear-gradient(rgba(0,212,255,0.1)_1px,transparent_1px),linear-gradient(90deg,rgba(0,212,255,0.1)_1px,transparent_1px)] bg-[size:20px_20px]"></div>
        </div>

        {/* Custom scrollbar styles */ }
        <style jsx global>{ `
          .scrollbar-hide {
            -ms-overflow-style: none;
            scrollbar-width: none;
          }
          .scrollbar-hide::-webkit-scrollbar {
            display: none;
          }
        `}</style>

        <Card className="relative bg-card/90 backdrop-blur-xl border-2 border-cyan-500/20 shadow-2xl shadow-cyan-500/10 p-6 md:p-8 rounded-2xl h-full">
          <div className="flex flex-col gap-6 h-full">

            <MessageList
              messages={ store.messages }
              endRef={ endRef }
              scrollContainerRef={ scrollContainerRef }
              onTopicUpdate={ handleTopicUpdate }
            />

            {/* Enhanced input area */ }
            <div className="border-t border-cyan-500/20 pt-4">
              {/* Input area */ }
              <div className="relative">
                <textarea
                  value={ store.input }
                  onChange={ (e) => (store.input = e.target.value) }
                  placeholder={ `Ask me anything about arXiv papers...` }
                  className="w-full min-h-[60px] max-h-[200px] px-4 py-3 bg-card/50 border border-cyan-400/30 focus:border-cyan-400 focus:ring-cyan-400/20 rounded-xl pr-12 resize-none text-sm placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-cyan-400/20"
                  rows={ 3 }
                  onKeyDown={ (e) => {
                    // Enter to send
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault()
                      send()
                    }
                    // Shift+Enter creates new line (default behavior)
                  } }
                  onInput={ (e) => {
                    // Auto-resize textarea
                    const target = e.target as HTMLTextAreaElement
                    target.style.height = 'auto'
                    target.style.height = Math.min(target.scrollHeight, 200) + 'px'
                  } }
                />
                <div className="absolute right-3 top-3">
                  <div className="w-2 h-2 bg-cyan-400 rounded-full animate-pulse"></div>
                </div>
              </div>

              {/* Bottom controls */ }
              <div className="flex justify-between items-center mt-3">
                {/* Left side - Keyboard shortcut hint */ }
                <div className="text-xs text-muted-foreground">
                  Press [ENTER] to send, [SHIFT] + [ENTER] for new line.
                </div>

                {/* Right side - Action buttons */ }
                <div className="flex gap-2">
                  {/* Send button */ }
                  <Button
                    onClick={ send }
                    disabled={ store.loading || !store.input.trim() }
                    className="bg-gradient-to-r from-cyan-500 to-blue-600 hover:from-cyan-600 hover:to-blue-700 text-white border-0 shadow-lg shadow-cyan-500/25 rounded-xl px-6"
                  >
                    <svg className="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={ 2 } d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                    </svg>
                    Send
                  </Button>
                </div>
              </div>
            </div>
          </div>
        </Card >
      </div>
    </div >
  )
})
