'use client'

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { Edit, Trash2, KeyRound, LogOut, Ellipsis, LayoutDashboard, MessageSquare } from 'lucide-react'
import { autorun, runInAction } from 'mobx'
import { useRouter, useSearchParams } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import Image from 'next/image'
import { Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarFooter, SidebarInset, SidebarMenu, SidebarMenuButton, SidebarMenuItem, SidebarRail, SidebarTrigger } from '@/components/ui/sidebar'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { useAuth } from '@/hooks/useAuth'
import { api } from '@/lib/api';
import { useTheme } from '@/components/theme/ThemeProvider';
import { LLM_KEYS_STORAGE_KEY, normalizeLlmKeyStore, readLlmKeyStore, writeLlmKeyStore, type LlmProviderId, type LlmKeyStore, type StoredLlmKey } from '@/lib/llmKeyStore'
import { Conversation, ConversationContent, ConversationEmptyState, ConversationScrollButton } from '@/components/ai-elements/conversation'
import type { StickToBottomContext } from 'use-stick-to-bottom'
import { isRecord, toA2AParts, setTopicHashInUrl, setMidHashInUrl, getMidFromUrl, createId, extractAgentKindFromSessionPayload, buildProviderAuthHeaders, isValidUuid, generateUuid } from './lib'
import { MessageList } from './components/MessageList'
import type { A2APart, AgentKind, ChatMessage, SessionItem, SessionFetchStatus, StreamResultPayload, StreamPayload, A2AResponse, AgentClientProps } from './types'
import ConversationHeader from './components/ConversationHeader'
import SessionsList from './components/SessionsList'
import SearchInputArea from './components/SearchInputArea'

const PRESET_QUESTIONS: Record<AgentKind, string[]> = {
  arxiv: [
    'What are the latest arXiv papers on diffusion models?',
    'Show me arXiv research on large language models for science.',
    'Find arXiv papers about graph neural networks for chemistry.',
  ],
  pubmed: [
    'Find PubMed studies about Alzheimer\'s disease biomarkers.',
    'What are the latest PubMed trials on mRNA vaccines?',
    'Show PubMed reviews on CRISPR gene editing safety.',
  ],
}

const providerByAgent: Record<AgentKind, LlmProviderId> = {
  arxiv: 'gemini',
  pubmed: 'gemini',
}

export default observer(({
  sessionStorageKey = 'all-agent-sessions',
}: AgentClientProps) => {
  const router = useRouter()
  const searchParams = useSearchParams()
  const markdownExtractionMode = 'robust' // Use robust for both

  const store = useLocalObservable(() => ({
    messages: [] as ChatMessage[],
    input: '',
    loading: false,
    sessionId: null as string | null,
    sessions: [] as SessionItem[],
    historyLoading: true,
    sessionsLoading: true,
    activeAgent: 'arxiv' as AgentKind,
    sessionCache: new Map<string, ChatMessage[]>(),
    sessionFetchState: new Map<string, SessionFetchStatus>(),
  }))
  const [sessionPendingDelete, setSessionPendingDelete] = useState<string | null>(null)
  const [isEditingTitle, setIsEditingTitle] = useState(false)
  const [draftSessionTitle, setDraftSessionTitle] = useState('')
  const [isInputFocused, setIsInputFocused] = useState(false)
  const [keyStore, setKeyStore] = useState<LlmKeyStore>({})
  const [isApiKeyDialogOpen, setIsApiKeyDialogOpen] = useState(false)
  const [apiKeyDraft, setApiKeyDraft] = useState('')
  const [apiKeyError, setApiKeyError] = useState<string | null>(null)
  const [isSigningOut, setIsSigningOut] = useState(false)
  const [isAccountMenuOpen, setIsAccountMenuOpen] = useState(false)
  const { themeId } = useTheme()
  const isSageTheme = themeId === 'sage'
  const chatBrandName = isSageTheme ? 'SAGE' : 'II-Commons'

  const titleInputRef = useRef<HTMLInputElement | null>(null)
  const titleInputSizerRef = useRef<HTMLSpanElement | null>(null)
  const lastLoadedSessionRef = useRef<string | null>(null)
  const expectedUrlSessionIdRef = useRef<string | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const conversationContextRef = useRef<StickToBottomContext | null>(null)
  const isComposingRef = useRef(false)
  const apiKeyProvisionPromiseRef = useRef<Promise<string> | null>(null)
  const apiKeyProvisionProviderRef = useRef<LlmProviderId | null>(null)
  const accountMenuTriggerRef = useRef<HTMLButtonElement | null>(null)

  const scrollToBottom = useCallback((options?: Parameters<StickToBottomContext['scrollToBottom']>[0]) => {
    const context = conversationContextRef.current
    if (!context) return
    try {
      const result = context.scrollToBottom(options ?? { animation: 'smooth' })
      if (result instanceof Promise) {
        result.catch(() => { })
      }
    } catch { }
  }, [])

  const persistKeyStore = useCallback((updater: (prev: LlmKeyStore) => LlmKeyStore) => {
    setKeyStore(prev => {
      const candidate = updater(prev)
      const normalized = normalizeLlmKeyStore(candidate)
      writeLlmKeyStore(normalized)
      return normalized
    })
  }, [])

  const setKeyForProvider = useCallback((provider: LlmProviderId, entry: StoredLlmKey | null) => {
    persistKeyStore(prev => {
      const next = { ...prev }
      if (entry) {
        next[provider] = entry
      } else {
        delete next[provider]
      }
      return next
    })
  }, [persistKeyStore])

  const activeProvider = providerByAgent[store.activeAgent]
  const activeKeyEntry = activeProvider ? keyStore[activeProvider] : undefined
  const activeKey = activeKeyEntry?.key?.trim() ?? ''

  const {
    user,
    isAuthenticated,
    isLoading: authLoading,
    login: startLogin,
    logout: performLogout,
  } = useAuth()

  const userDisplayName = useMemo(() => {
    if (!user) return ''
    const { name, email, sub } = user
    if (name && name.trim().length > 0) return name.trim()
    if (email && email.trim().length > 0) return email.trim()
    return sub
  }, [user])

  const userSecondaryText = useMemo(() => {
    if (!user) return ''
    if (user.email && user.email !== userDisplayName) {
      return user.email
    }
    return ''
  }, [user, userDisplayName])

  useEffect(() => {
    const disposer = autorun(() => {
      const sessionId = store.sessionId
      if (!sessionId) return

      const snapshot = store.messages.map(message => ({ ...message }))

      runInAction(() => {
        store.sessionCache.set(sessionId, snapshot)
      })
    })

    return () => {
      disposer()
    }
  }, [store])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const stored = readLlmKeyStore()
    const nextStore: LlmKeyStore = { ...stored }
    try {
      const legacyKey = window.localStorage.getItem('ii-commons-a2a-api-key')
      if (legacyKey && legacyKey.trim()) {
        nextStore.gemini = {
          key: legacyKey.trim(),
          source: 'byok',
          updatedAt: Date.now(),
        }
        window.localStorage.removeItem('ii-commons-a2a-api-key')
        writeLlmKeyStore(nextStore)
      }
    } catch { }

    if (Object.keys(nextStore).length > 0) {
      setKeyStore(nextStore)
    }
  }, [])

  useEffect(() => {
    if (isApiKeyDialogOpen) {
      return
    }
    setApiKeyDraft(activeKey)
  }, [activeKey, isApiKeyDialogOpen])

  const handleSignOut = useCallback(async () => {
    setIsAccountMenuOpen(false)
    setIsSigningOut(true)
    try {
      await performLogout()
    } finally {
      setIsSigningOut(false)
      setIsApiKeyDialogOpen(false)
      setApiKeyDraft('')
      setApiKeyError(null)
      apiKeyProvisionPromiseRef.current = null
      apiKeyProvisionProviderRef.current = null
      persistKeyStore(() => ({}))
      accountMenuTriggerRef.current?.focus()
    }
  }, [performLogout, persistKeyStore])
  const clearAllKeys = useCallback(() => {
    apiKeyProvisionPromiseRef.current = null
    apiKeyProvisionProviderRef.current = null
    setApiKeyDraft('')
    setApiKeyError(null)
    persistKeyStore(() => ({}))
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.removeItem(LLM_KEYS_STORAGE_KEY)
      } catch { }
    }
  }, [persistKeyStore])
  

  const handleSaveApiKey = useCallback(() => {
    if (!activeProvider) {
      setIsApiKeyDialogOpen(false)
      return
    }
    const nextKey = apiKeyDraft.trim()
    if (nextKey) {
      const entry: StoredLlmKey = {
        key: nextKey,
        source: 'byok',
        updatedAt: Date.now(),
      }
      setKeyForProvider(activeProvider, entry)
    } else {
      setKeyForProvider(activeProvider, null)
    }
    setApiKeyDraft(nextKey)
    setApiKeyError(null)
    setIsApiKeyDialogOpen(false)
  }, [activeProvider, apiKeyDraft, setKeyForProvider])

  const openApiKeyDialog = useCallback(() => {
    setApiKeyDraft(activeKey)
    setIsAccountMenuOpen(false)
    setIsApiKeyDialogOpen(true)
  }, [activeKey])

  const handleClearStoredKeys = useCallback(() => {
    if (typeof window !== 'undefined') {
      const confirmed = window.confirm('Remove all stored LLM API keys from this browser?')
      if (!confirmed) {
        return
      }
    }
    clearAllKeys()
  }, [clearAllKeys])

  // Session management functions
  const loadSessions = useCallback((): SessionItem[] => {
    try {
      const stored = localStorage.getItem(sessionStorageKey)
      if (!stored) return []
      const sessions = JSON.parse(stored) as SessionItem[]
      return sessions
    } catch {
      return []
    }
  }, [sessionStorageKey])

  const saveSessions = useCallback((sessions: SessionItem[]) => {
    try {
      localStorage.setItem(sessionStorageKey, JSON.stringify(sessions))
    } catch {
      // Ignore storage errors
    }
  }, [sessionStorageKey])

  const sortSessions = useCallback(() => {
    store.sessions.sort((a, b) => b.touched_at - a.touched_at)
  }, [store])

  const addOrUpdateSession = useCallback((sessionId: string, name?: string, agent?: AgentKind) => {
    const now = Date.now()
    const existingIndex = store.sessions.findIndex(s => s.id === sessionId)

    let sessionsModified = false

    runInAction(() => {
      if (existingIndex >= 0) {
        // Update existing session's timestamp and name if provided
        const session = store.sessions[existingIndex]
        session.touched_at = now
        if (name && session.name !== name) {
          session.name = name
          sessionsModified = true
        }
        if (agent && session.agent !== agent) {
          session.agent = agent
          sessionsModified = true
        }
      } else {
        // Add new session to the top
        const newSession: SessionItem = {
          id: sessionId,
          name: name || '',
          touched_at: now,
          agent: agent ?? store.activeAgent,
        }
        store.sessions.unshift(newSession)
        sessionsModified = true
      }

      // Trim sessions if over the limit
      if (store.sessions.length > 50) {
        const keptSessions = store.sessions.slice(0, 50)
        const removedSessions = store.sessions.slice(50)
        store.sessions = keptSessions
        for (const removed of removedSessions) {
          store.sessionCache.delete(removed.id)
          store.sessionFetchState.delete(removed.id)
        }
        sessionsModified = true
      }
    })

    // Save sessions to localStorage if they were modified
    if (sessionsModified) {
      saveSessions(store.sessions)
    }
  }, [store, saveSessions])

  // Initialize sessions from localStorage
  useEffect(() => {
    const storedSessions = loadSessions()
    runInAction(() => {
      store.sessions = storedSessions
      sortSessions()
      store.sessionsLoading = false
    })
  }, [store, loadSessions, sortSessions])

  // Unified session handling: load session and restore chat history
  const loadSession = useCallback(async (sessionId: string) => {
    if (!isValidUuid(sessionId)) return

    const existingSession = store.sessions.find(s => s.id === sessionId)
    let sessionAgent: AgentKind = existingSession?.agent ?? store.activeAgent

    if (existingSession?.agent && existingSession.agent !== store.activeAgent) {
      runInAction(() => {
        store.activeAgent = existingSession.agent as AgentKind
      })
    }

    const fetchState = store.sessionFetchState.get(sessionId)
    const isFetchInFlight = fetchState === 'loading'
    const shouldFetch = fetchState !== 'loaded'
    const cached = store.sessionCache.get(sessionId)

    lastLoadedSessionRef.current = sessionId
    runInAction(() => {
      store.sessionId = sessionId
      store.historyLoading = shouldFetch
      store.messages = cached ? cached.map(message => ({ ...message })) : []
    })
    addOrUpdateSession(sessionId, existingSession?.name, sessionAgent)

    const resolvedSession = store.sessions.find(s => s.id === sessionId)
    const resolvedTopic = resolvedSession?.name?.trim()
    if (!shouldFetch) {
      setTopicHashInUrl(resolvedTopic || undefined)
    }

    if (!shouldFetch || isFetchInFlight) {
      return
    }

    runInAction(() => {
      store.sessionFetchState.set(sessionId, 'loading')
    })

    let nextFetchState: SessionFetchStatus = 'loaded'
    let nextHistoryLoading = false

    try {
      const resp = await api.session.fetchSessionById(sessionId);
      if (lastLoadedSessionRef.current !== sessionId) {
        nextFetchState = 'idle'
        nextHistoryLoading = store.historyLoading
        return
      }

      if (!resp.ok) {
        nextFetchState = 'idle'
      } else {
        const data = (await resp.json()) as {
          session?: (Record<string, unknown> & { session_id?: string; topic?: string })
          history?: Array<{ user_message?: string; agent_message?: string }>
        }
        if (lastLoadedSessionRef.current !== sessionId) {
          nextFetchState = 'idle'
          nextHistoryLoading = store.historyLoading
          return
        }
        const history = Array.isArray(data.history) ? data.history : []
        const resolvedAgent = extractAgentKindFromSessionPayload(data.session) ?? sessionAgent

        if (resolvedAgent !== sessionAgent) {
          sessionAgent = resolvedAgent
          runInAction(() => {
            store.activeAgent = resolvedAgent
          })
        }

        const restored: ChatMessage[] = []
        for (const h of history) {
          const u = (h.user_message || '').trim()
          const a = (h.agent_message || '').trim()
          if (u) restored.push({ id: createId(), role: 'user', content: u })
          if (a) restored.push({ id: createId(), role: 'assistant', content: a, agent: sessionAgent })
        }

        const topicFromResponse = typeof data.session?.topic === 'string' && data.session.topic
          ? data.session.topic
          : undefined
        if (topicFromResponse || sessionAgent !== existingSession?.agent) {
          addOrUpdateSession(sessionId, topicFromResponse, sessionAgent)
        }

        runInAction(() => {
          if (store.historyLoading) {
            store.messages = restored
            if (topicFromResponse) {
              setTopicHashInUrl(topicFromResponse)
            }
          }
        })
      }
    } catch {
      nextFetchState = 'idle'
    } finally {
      runInAction(() => {
        store.historyLoading = nextHistoryLoading;
        store.sessionFetchState.set(sessionId, nextFetchState)
      })
    }
  }, [store, addOrUpdateSession])

  /**
   * Select an existing session and push a history entry.
   * Uses `window.history.pushState` so browser back/forward restores prior sessions
   * while avoiding Next.js soft navigation and Suspense remounts.
   */
  const selectSession = (sessionId: string) => {
    if (lastLoadedSessionRef.current === sessionId) {
      return
    }
    loadSession(sessionId)

    // Clear input and loading state
    runInAction(() => {
      store.input = ''
      store.loading = false
    })

    const url = new URL(window.location.href)
    url.searchParams.set('sid', sessionId)
    expectedUrlSessionIdRef.current = sessionId
    // Push a history entry without triggering Next.js navigation
    try { window.history.pushState(null, '', url.pathname + url.search) } catch { }
  }

  /**
   * Delete a conversation from local history.
   * If the deleted one is active and there are no remaining sessions,
   * clear session state and remove `sid` from URL to display the welcome screen.
   */
  const deleteSession = useCallback((sessionId: string) => {
    let updatedSessions: SessionItem[] = []

    // Remove from sessions list
    runInAction(() => {
      store.sessions = store.sessions.filter(s => s.id !== sessionId)
      updatedSessions = store.sessions.slice()
    })
    saveSessions(updatedSessions)

    runInAction(() => {
      store.sessionCache.delete(sessionId)
      store.sessionFetchState.delete(sessionId)
    })

    // If this was the current session, select the most recently used one or create new
    if (store.sessionId === sessionId) {
      const remainingSessions = [...updatedSessions].sort((a, b) => b.touched_at - a.touched_at)
      const mostRecentSession = remainingSessions.length > 0 ? remainingSessions[0] : null

      if (mostRecentSession) {
        loadSession(mostRecentSession.id)

        runInAction(() => {
          store.input = ''
          store.loading = false
        })

        const url = new URL(window.location.href)
        url.searchParams.set('sid', mostRecentSession.id)
        expectedUrlSessionIdRef.current = mostRecentSession.id
        // Update address bar without triggering Next.js navigation
        try { window.history.replaceState(null, '', url.pathname + url.search) } catch { }
      } else {
        // No sessions remain: clear current selection and show welcome state.
        runInAction(() => {
          store.sessionId = null
          store.input = ''
          store.loading = false
          store.messages = []
          store.historyLoading = false
        })

        const url = new URL(window.location.href)
        url.searchParams.delete('sid')
        const newUrl = url.pathname + (url.search || '') + (url.hash || '')
        try { window.history.replaceState(null, '', newUrl) } catch { }
        expectedUrlSessionIdRef.current = null
        // Do not navigate; only update the address bar
        setTopicHashInUrl('')
      }
    }
  }, [store, loadSession, saveSessions])

  // Initialize session ID from URL or generate new one
  useEffect(() => {
    const urlSessionId = searchParams.get('sid')

    if (expectedUrlSessionIdRef.current && urlSessionId !== expectedUrlSessionIdRef.current) {
      return
    }

    if (expectedUrlSessionIdRef.current && urlSessionId === expectedUrlSessionIdRef.current) {
      expectedUrlSessionIdRef.current = null
    }

    // If URL has a valid sid, only load it when we're not mid-send.
    if (urlSessionId && isValidUuid(urlSessionId)) {
      if (store.loading) {
        // Avoid resetting the UI while a send/stream is in progress.
        return
      }
      if (lastLoadedSessionRef.current !== urlSessionId) {
        lastLoadedSessionRef.current = urlSessionId
        loadSession(urlSessionId)
      }
      return
    }
    // No sid in URL: do NOT auto-create a session.
    // Simply show the welcome screen by marking history as not loading.
    if (!store.sessionId && !lastLoadedSessionRef.current) {
      runInAction(() => {
        store.historyLoading = false
        store.sessionId = null
      })
      setTopicHashInUrl('')
    }
  }, [searchParams, store.sessionId, loadSession])

  // Update URL when session ID changes
  useEffect(() => {
    if (store.sessionId) {
      const url = new URL(window.location.href)
      const currentSid = url.searchParams.get('sid')
      if (currentSid !== store.sessionId) {
        url.searchParams.set('sid', store.sessionId)
        expectedUrlSessionIdRef.current = store.sessionId
        // Reflect session id in the address bar without causing navigation
        try { window.history.replaceState(null, '', url.pathname + url.search) } catch { }
      }
    }
  }, [store.sessionId])

  /**
   * Handle browser back/forward navigation across sessions.
   * Reads `sid` from the current URL and loads the session or shows welcome state
   * without triggering Next.js navigation or Suspense remounts.
   */
  useEffect(() => {
    const onPopState = () => {
      try {
        const url = new URL(window.location.href)
        const urlSid = url.searchParams.get('sid')

        // Avoid resetting UI during in-flight send/stream
        if (store.loading) {
          return
        }

        if (urlSid && isValidUuid(urlSid)) {
          if (lastLoadedSessionRef.current !== urlSid) {
            lastLoadedSessionRef.current = urlSid
            loadSession(urlSid)
          }
        } else {
          // No sid present: show welcome state
          runInAction(() => {
            store.historyLoading = false
            store.sessionId = null
            store.messages = []
          })
          setTopicHashInUrl('')
        }
      } catch { }
    }
    window.addEventListener('popstate', onPopState)
    return () => {
      window.removeEventListener('popstate', onPopState)
    }
  }, [loadSession, store.loading])

  const midScrollAttemptRef = useRef<number>(0)
  const midScrolledRef = useRef<boolean>(false)
  const midRetryTimeoutRef = useRef<number | null>(null)
  const midEarlyAttemptTimeoutRef = useRef<number | null>(null)

  // Try to scroll to #mid target, with retries until element exists
  const attemptScrollToMid = useCallback((): boolean => {
    try {
      const mid = getMidFromUrl()
      if (!mid) return false
      const el = document.getElementById(`msg-${mid}`)
      if (el) {
        el.scrollIntoView({ block: 'start', behavior: 'auto' })
        midScrolledRef.current = true

        return true
      }
      if (midScrollAttemptRef.current < 20) { // retry up to ~1s (20 * 50ms)
        midScrollAttemptRef.current += 1

        if (midRetryTimeoutRef.current) {
          clearTimeout(midRetryTimeoutRef.current)
        }
        midRetryTimeoutRef.current = window.setTimeout(() => {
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

  // Cleanup any pending mid-related timeouts on unmount
  useEffect(() => {
    return () => {
      if (midRetryTimeoutRef.current) {
        clearTimeout(midRetryTimeoutRef.current)
        midRetryTimeoutRef.current = null
      }
      if (midEarlyAttemptTimeoutRef.current) {
        clearTimeout(midEarlyAttemptTimeoutRef.current)
        midEarlyAttemptTimeoutRef.current = null
      }
    }
  }, [])

  const clearMidAnchor = useCallback(() => {
    midScrolledRef.current = false
    try {
      const currentMid = getMidFromUrl()
      if (currentMid) {
        setMidHashInUrl(null)
      }
    } catch { }
  }, [])

  // On mount, if hash already has mid, kick off an early scroll attempt before messages
  useEffect(() => {
    const mid = getMidFromUrl()
    if (mid) {
      if (midEarlyAttemptTimeoutRef.current) {
        clearTimeout(midEarlyAttemptTimeoutRef.current)
      }
      midEarlyAttemptTimeoutRef.current = window.setTimeout(() => {
        if (!midScrolledRef.current) attemptScrollToMid()
      }, 0)
    }
  }, [attemptScrollToMid])

  useEffect(() => {
    if (store.messages.length === 0) return
    try {
      const mid = getMidFromUrl()
      if (mid && !midScrolledRef.current) {
        void attemptScrollToMid()
      }
    } catch { }
  }, [store.messages.length, attemptScrollToMid])

  /**
   * Start a new conversation without immediately creating a session id.
   * Clears state and removes `sid` from the URL. A `sid` will be created
   * lazily on the first send.
   */
  const startNewConversation = () => {
    // Do NOT create a new session. Clear state and show welcome.
    runInAction(() => {
      store.sessionId = null
      store.messages = []
      store.input = ''
      store.loading = false
      store.historyLoading = false
    })
    const url = new URL(window.location.href)
    url.searchParams.delete('sid')
    const newUrl = url.pathname + (url.search || '') + (url.hash || '')
    // Push a history entry to allow going back to previous session
    try { window.history.pushState(null, '', newUrl) } catch { }
    expectedUrlSessionIdRef.current = null
    setTopicHashInUrl('')
  }

  // Handle topic update from assistant messages
  const handleTopicUpdate = useCallback((topic: string) => {
    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, topic, store.activeAgent)
      // Reflect topic in URL hash
      setTopicHashInUrl(topic)
    }
  }, [store.sessionId, store.activeAgent, addOrUpdateSession])

  /**
   * Send a prompt to the active agent. If no session exists yet,
   * lazily create a `sid`, update the URL and sessions list, then
   * stream assistant output.
   */
  const send = async (overrideText?: string) => {
    let a2aEndpoint: string
    switch (store.activeAgent) {
      case 'arxiv':
        a2aEndpoint = api.a2a.agent()
        break
      case 'pubmed':
        a2aEndpoint = api.a2a.pubmed()
        break
      default:
        a2aEndpoint = api.a2a.agent()
        break
    }

    const rawText = overrideText ?? store.input
    const text = rawText.trim()
    if (!text || store.loading) return

    // If there is no session yet, create one now (first send).
    if (!store.sessionId) {
      const newSessionId = generateUuid()
      runInAction(() => {
        store.sessionId = newSessionId
      })
      // Prevent the initialization effect from re-loading this fresh session
      // and clearing current in-flight messages.
      lastLoadedSessionRef.current = newSessionId
      addOrUpdateSession(newSessionId, undefined, store.activeAgent)
      const url = new URL(window.location.href)
      url.searchParams.set('sid', newSessionId)
      expectedUrlSessionIdRef.current = newSessionId
      // Update address bar without triggering Next.js navigation
      try { window.history.replaceState(null, '', url.pathname + url.search) } catch { }
    }

    const userMsg: ChatMessage = { id: createId(), role: 'user', content: text }
    runInAction(() => {
      store.historyLoading = false
      store.messages.push(userMsg)
      store.input = ''
    })
    clearMidAnchor()
    scrollToBottom({ animation: 'smooth' })

    if (typeof window !== 'undefined') {
      window.requestAnimationFrame(() => {
        const textarea = textareaRef.current
        if (textarea) {
          textarea.style.height = 'auto'
        }
      })
    }

    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, undefined, store.activeAgent)
    }

    const authToken = activeKey

    runInAction(() => {
      store.loading = true
    })

    // Create assistant message placeholder for streaming
    const assistantMsg: ChatMessage = {
      id: createId(),
      role: 'assistant',
      content: 'Processing...',
      agent: store.activeAgent,
    }
    const assistantMsgId = assistantMsg.id
    let assistantIndex = -1
    runInAction(() => {
      store.messages.push(assistantMsg)
      assistantIndex = store.messages.length - 1
    })
    clearMidAnchor()

    const updateAssistantContent = (incoming: string, isFinal: boolean) => {
      if (!incoming) return

      let finalContent = ''

      runInAction(() => {
        let index = store.messages.findIndex(m => m.id === assistantMsgId)
        if (index === -1) index = assistantIndex
        if (index < 0 || index >= store.messages.length) {
          return
        }

        const target = store.messages[index]
        if (!target || target.role !== 'assistant') {
          return
        }

        const current = target.content
        let nextContent: string
        if (isFinal || current === 'Processing...' || incoming.startsWith(current)) {
          nextContent = incoming
        } else {
          nextContent = current + incoming
        }

        const sanitized = nextContent
          .replace(/Change topic to:[^\r\n]*/gi, '')
          .replace(/^\s*-\s*Article ID:[^\r\n]*$/gim, '')
          .trimStart()
        finalContent = sanitized.length > 0 ? sanitized : nextContent

        assistantIndex = index
        store.messages[index] = {
          ...target,
          content: finalContent,
        }

      })

      if (isFinal) {
        const topicMatch = incoming.match(/Change topic to:\s*([^\r\n]+)/i)
        if (topicMatch) {
          const topic = topicMatch[1].trim()
          if (topic) {
            handleTopicUpdate(topic)
          }
        }
      }
    }

    const appendTextFromParts = (parts: A2APart[], isFinal: boolean) => {
      if (!parts || !parts.length) return
      const textParts = parts
        .filter((part: A2APart) => part.kind === 'text')
        .map((part: A2APart) => part.text)
        .join('')
      if (!textParts) return
      updateAssistantContent(textParts, isFinal)
    }

    const applyParsedStreamingPayload = (parsed: unknown) => {
      if (!parsed || !isRecord(parsed)) return

      const payload = parsed as StreamPayload
      const result = payload.result as StreamResultPayload | undefined
      const isFinal = Boolean(result?.final)

      const appendFromUnknown = (candidate: unknown): boolean => {
        if (candidate === undefined || candidate === null) {
          return false
        }
        const parts = toA2AParts(candidate)
        if (!parts) return false
        appendTextFromParts(parts, isFinal)
        return true
      }

      if (result) {
        const appended =
          appendFromUnknown(result.parts) ||
          appendFromUnknown(result.message?.parts) ||
          appendFromUnknown(result.status?.message?.parts)
        if (appended) {
          return
        }
      }

      if (typeof payload.text === 'string' && payload.text) {
        updateAssistantContent(payload.text, isFinal)
        return
      }

    }

    try {
      // Build full JSON-RPC body per A2A spec
      const jsonrpcRequest = {
        jsonrpc: '2.0',
        method: 'message/stream',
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
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream, application/json',
        ...buildProviderAuthHeaders(activeProvider, authToken ?? ''),
      }
      const resp = await fetch(a2aEndpoint, {
        method: 'POST',
        credentials: 'include',
        headers,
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

                  applyParsedStreamingPayload(parsed)
                } catch (error) {
                  console.warn('Failed to parse SSE data:', data, 'Error:', error)
                  // If it's not valid JSON, treat as plain text
                  if (data && typeof data === 'string') {
                    updateAssistantContent(data, false)
                  }
                }
              } else if (trimmedLine.startsWith('{')) {
                // JSON Lines format
                try {
                  const parsed = JSON.parse(trimmedLine)
                  applyParsedStreamingPayload(parsed)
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

        const result = responseData.result as StreamResultPayload | undefined
        const extractText = (candidate: unknown): string | null => {
          const parts = toA2AParts(candidate)
          if (!parts) return null
          return parts
            .filter((part: A2APart) => part.kind === 'text')
            .map((part: A2APart) => part.text)
            .join('')
        }

        const textFromResult =
          extractText(result?.parts) ??
          extractText(result?.message?.parts) ??
          extractText(result?.status?.message?.parts)

        runInAction(() => {
          store.messages[assistantIndex].content = textFromResult || 'No response received'
        })
      }

    } catch (e) {
      runInAction(() => {
        store.messages[assistantIndex].content = e instanceof Error ? e.message : 'Unknown error'
      })
    } finally {
      runInAction(() => {
        store.loading = false
      })
    }
  }

  const activeSession = store.sessions.find((session) => session.id === store.sessionId)
  const activeSessionTitle =
    activeSession?.name?.trim() || (store.sessionId ? `Chat ${store.sessionId.slice(0, 4)}` : 'New conversation')
  const messageStatusLabel =
    store.messages.length > 0
      ? `${store.messages.length} ${store.messages.length === 1 ? 'message' : 'messages'}`
      : 'Ready when you are'
  const activeSessionAgent: AgentKind = store.sessionId
    ? (store.sessions.find((session) => session.id === store.sessionId)?.agent ?? store.activeAgent)
    : store.activeAgent

  useEffect(() => {
    if (!isEditingTitle) {
      setDraftSessionTitle(activeSessionTitle)
    }
  }, [activeSessionTitle, isEditingTitle])

  useEffect(() => {
    if (isEditingTitle && titleInputRef.current) {
      titleInputRef.current.focus()
      titleInputRef.current.select()
    }
  }, [isEditingTitle])

  useLayoutEffect(() => {
    if (typeof window === 'undefined') return
    const input = titleInputRef.current
    if (!input) return

    if (!isEditingTitle) {
      input.style.width = ''
      return
    }

    const sizer = titleInputSizerRef.current
    if (!sizer) return

    const computedStyle = window.getComputedStyle(input)
    const paddingLeft = Number.parseFloat(computedStyle.paddingLeft) || 0
    const paddingRight = Number.parseFloat(computedStyle.paddingRight) || 0
    const minWidthFromStyle = Number.parseFloat(computedStyle.minWidth) || 0
    const measuredWidth = sizer.offsetWidth + paddingLeft + paddingRight + 4
    const width = Math.max(120, minWidthFromStyle, Math.ceil(measuredWidth))
    input.style.width = `${width}px`
  }, [draftSessionTitle, isEditingTitle])

  const commitSessionTitle = useCallback(() => {
    const trimmed = draftSessionTitle.trim()
    if (!store.sessionId) {
      setIsEditingTitle(false)
      return
    }

    if (trimmed && trimmed !== activeSession?.name?.trim()) {
      handleTopicUpdate(trimmed)
    }

    const nextTitle = trimmed || activeSessionTitle
    setDraftSessionTitle(nextTitle)
    setIsEditingTitle(false)
  }, [activeSession?.name, activeSessionTitle, draftSessionTitle, handleTopicUpdate, store.sessionId])

  const cancelSessionTitleEdit = useCallback(() => {
    setIsEditingTitle(false)
    setDraftSessionTitle(activeSessionTitle)
  }, [activeSessionTitle])

  const sessionTitlePlaceholder = 'Rename conversation'

  const placeholderText =
    store.activeAgent === 'pubmed'
      ? 'Ask me anything about PubMed literature...'
      : 'Ask me anything about arXiv papers...'

  const isInitialLoading = store.historyLoading && store.messages.length === 0
  const showWelcomeScreen = !store.historyLoading && store.messages.length === 0
  const activePresetQuestions = PRESET_QUESTIONS[store.activeAgent].slice(0, 3)
  const showPresetQuestions = showWelcomeScreen && store.input.trim().length === 0

  useEffect(() => {
    if (!showWelcomeScreen) return
    const textarea = textareaRef.current
    if (!textarea) return
    const frame = requestAnimationFrame(() => {
      textarea.focus()
      setIsInputFocused(true)
    })
    return () => cancelAnimationFrame(frame)
  }, [showWelcomeScreen])

  const handlePresetQuestionSelect = (question: string) => {
    if (store.loading) return
    runInAction(() => {
      store.input = question
    })
    textareaRef.current?.focus()
    void send(question)
  }

  const sessionButtonBaseClass = isSageTheme
    ? '!text-white hover:!text-white data-[active=true]:!text-white data-[active=true]:hover:!text-white'
    : 'text-default-base hover:text-default-base data-[active=true]:text-[#BAE9F4] data-[active=true]:hover:text-[#BAE9F4]'
  const sessionButtonClass = `${sessionButtonBaseClass} data-[active=true]:bg-default-active data-[state=open]:bg-default-active transition-colors`

  /**
   * Render the message input area using the modular SearchInputArea component.
   * Keeps behavior and styling aligned with the original implementation.
   */
  const renderInputArea = (variant: 'welcome' | 'chat') => {
    return (
      <SearchInputArea
        variant={variant}
        input={store.input}
        setInput={(val) => {
          runInAction(() => { store.input = val })
        }}
        activeAgent={store.activeAgent}
        setActiveAgent={(agent) => {
          runInAction(() => { store.activeAgent = agent })
          requestAnimationFrame(() => { textareaRef.current?.focus() })
        }}
        loading={store.loading}
        isSageTheme={isSageTheme}
        isInputFocused={isInputFocused}
        setIsInputFocused={setIsInputFocused}
        textareaRef={textareaRef}
        isComposingRef={isComposingRef}
        placeholderText={placeholderText}
        showPresetQuestions={showPresetQuestions}
        activePresetQuestions={activePresetQuestions}
        chatBrandName={chatBrandName}
        onPresetQuestionSelect={handlePresetQuestionSelect}
        onSend={(overrideText) => { if (overrideText) { void send(overrideText) } else { void send() } }}
      />
    )
  }

  return (
    <>
      <Sidebar className={`border-r border-border/60 text-default-base ${isSageTheme ? 'bg-brand-surface-primary' : 'bg-card'}`}>
        <SidebarHeader className="">
          <div className={`flex items-center rounded-lg px-2 py-2 ${isSageTheme ? 'w-full justify-center' : 'gap-3'}`}>
            { isSageTheme ? (
              <Image
                src="/logo-sage.png"
                alt="Sage logo"
                width={ 160 }
                height={ 40 }
                className="h-8 w-auto"
                priority
              />
            ) : (
              <>
                <Image src="/Sky-Logo-icon-only.webp" alt="II-Agent Logo" width={ 32 } height={ 32 } />
                <div className="flex flex-col">
                  <span className="text-sm font-semibold tracking-tight text-foreground">
                    <span className='relative text-default-highlight text-[#ffffff]'>
                      II-Commons
                      <span className="text-default-highlight text-[#ffffff] text-[8px] absolute -right-6 -top-1">BETA</span>
                    </span>
                  </span>
                </div>
              </>
            ) }
          </div>
          <Button
            onClick={ startNewConversation }
            className="w-full justify-center gap-2 bg-brand-accent text-background hover:bg-brand-accent/85"
          >
            <Edit className="h-4 w-4" />
            New Chat
          </Button>
        </SidebarHeader>
        <SidebarContent className="scrollbar-custom">
          <SessionsList
            label="Recent conversations"
            sessionsLoading={store.sessionsLoading}
            sessions={store.sessions}
            currentSessionId={store.sessionId}
            selectSession={selectSession}
            deleteSession={deleteSession}
            sessionPendingDelete={sessionPendingDelete}
            setSessionPendingDelete={setSessionPendingDelete}
            sessionButtonClass={sessionButtonClass}
          />
          <SidebarGroup className="mt-auto">
            <SidebarGroupLabel>Access</SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild>
                    <button
                      type="button"
                      className="text-default-base flex w-full items-center gap-2"
                      onClick={ openApiKeyDialog }
                    >
                      <KeyRound className="h-4 w-4 text-default-base" />
                      <span className="flex-1 truncate text-default-base">Bring your own key</span>
                    </button>
                  </SidebarMenuButton>
                </SidebarMenuItem>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild>
                    <button
                      type="button"
                      className="text-default-base flex w-full items-center gap-2"
                      onClick={ handleClearStoredKeys }
                    >
                      <Trash2 className="h-4 w-4 text-default-base" />
                      <span className="flex-1 truncate text-default-base">Clear stored keys</span>
                    </button>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        </SidebarContent>
        <SidebarFooter className={ `px-3 pb-4 ${isAuthenticated ? 'border-t border-border/60 p-2' : ''}` }>
          <Dialog
            open={ isApiKeyDialogOpen }
            onOpenChange={ (open) => {
              setIsApiKeyDialogOpen(open)
              if (open) {
                setIsAccountMenuOpen(false)
                setApiKeyDraft(activeKey)
              } else {
                accountMenuTriggerRef.current?.focus()
              }
            } }
          >
            <DialogContent className="border border-border/60 bg-card">
              <DialogHeader>
                <DialogTitle>Bring your own key</DialogTitle>
                <DialogDescription className="dark:text-[#B3B3B3]">
                  Please paste your Gemini API key here. We will store it only in this browser and ensure it is not shared with anyone.
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-2">
                <label
                  className="text-xs font-semibold uppercase tracking-wide"
                  htmlFor="api-key-input"
                >
                  Gemini API key
                </label>
                <Input
                  id="api-key-input"
                  type="password"
                  value={ apiKeyDraft }
                  onChange={ (event) => setApiKeyDraft(event.target.value) }
                  placeholder="Paste your API key"
                  className="border-border/40 bg-card focus-visible:ring-[hsl(var(--ring))] dark:placeholder:text-[#B3B3B3]"
                />
              </div>
              <DialogFooter>
                <DialogClose asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    className="border border-transparent text-foreground hover:border-border/30 hover:bg-transparent hover:text-foreground/70"
                  >
                    Cancel
                  </Button>
                </DialogClose>
                <Button
                  type="button"
                  onClick={ handleSaveApiKey }
                  className="bg-brand-accent text-background hover:bg-brand-accent/90"
                >
                  Save
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
          { apiKeyError ? (
            <p className="mb-2 text-xs text-red-300">
              { apiKeyError }
            </p>
          ) : null }
          { authLoading ? (
            <Skeleton className="h-12 w-full bg-foreground/10" />
          ) : isAuthenticated ? (
            <DropdownMenu open={ isAccountMenuOpen } onOpenChange={ setIsAccountMenuOpen }>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  className="group flex h-12 w-full items-center justify-between gap-3 rounded-lg px-3 text-left text-sm font-medium text-default-base transition-colors hover:bg-foreground/10 hover:text-default-base"
                  ref={ accountMenuTriggerRef }
                >
                  <span className="flex flex-col text-left">
                    <span className="text-sm font-semibold text-default-base">{ userDisplayName }</span>
                    { userSecondaryText ? (
                      <span className="text-xs text-default-base">{ userSecondaryText }</span>
                    ) : null }
                  </span>
                  <Ellipsis
                    className="h-4 w-4 text-brand-accent/40 opacity-0 transition-all duration-150 group-hover:opacity-100 group-hover:text-default-base group-focus-visible:opacity-100 group-focus-visible:text-default-base"
                    aria-hidden="true"
                  />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent side="right" align="end" className="w-56 border border-border/60 bg-card text-default-base">
                <DropdownMenuItem
                  onSelect={ (event) => {
                    event.preventDefault()
                    setIsAccountMenuOpen(false)
                    router.push('/dashboard')
                  } }
                  className="flex cursor-pointer items-center gap-2 text-sm text-default-base hover:bg-foreground/10 hover:text-default-base focus:bg-foreground/10 focus:text-default-base"
                >
                  <LayoutDashboard className="h-4 w-4 text-default-base" />
                  Dashboard
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={ (event) => {
                    event.preventDefault()
                    setIsAccountMenuOpen(false)
                    void handleSignOut()
                  } }
                  disabled={ isSigningOut }
                  className="flex cursor-pointer items-center gap-2 text-sm text-default-base hover:bg-foreground/10 hover:text-default-base focus:bg-foreground/10 focus:text-default-base disabled:cursor-not-allowed disabled:text-default-base/60"
                >
                  <LogOut className="h-4 w-4 text-default-base" />
                  { isSigningOut ? 'Signing out…' : 'Sign out' }
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <Button
              className="h-12 w-full justify-center bg-background border border-brand-accent hover:bg-background hover:border-brand-accent/80"
              onClick={ () => {
                startLogin()
              } }
            >
              Register / Log in
            </Button>
          ) }
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className={`${isSageTheme ? 'bg-background bg-gradient-hero' : 'bg-background'} text-default-base h-screen`}>
        { isInitialLoading ? (
          <div className="flex flex-1 min-h-0 flex-col">
            <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-border/60 bg-background/95 px-4 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-border/60 text-default-base hover:bg-muted/30 dark:text-[#CFFAFE] dark:hover:text-[#CFFAFE] dark:[&_svg]:text-[#CFFAFE]" />
              <div className="flex min-w-0 flex-1 items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-4 w-32 bg-foreground/10" />
                  <Skeleton className="h-3 w-20 bg-foreground/10" />
                </div>
                <Skeleton className="h-8 w-24 bg-foreground/10" />
              </div>
            </div>
            <div className="flex flex-1 min-h-0 flex-col">
              <div className="flex-1 overflow-hidden px-4 py-6">
                <div className="mx-auto w-full max-w-4xl space-y-6">
                  { [0, 1, 2].map((index: number) => {
                    const isUserPlaceholder = index % 2 === 1
                    const bubbleWidths = isUserPlaceholder ? ['w-40', 'w-52'] : ['w-32', 'w-60', 'w-48']
                    return (
                      <div
                        key={ `loading-msg-${index}` }
                        className={ `flex w-full ${isUserPlaceholder ? 'justify-end' : 'justify-start'}` }
                      >
                        <div
                          className={ `flex w-full max-w-3xl flex-col gap-2 ${isUserPlaceholder ? 'items-end text-right' : 'items-start text-left'}` }
                        >
                          { !isUserPlaceholder && (
                            <div className="flex items-center gap-2 text-xs text-muted-foreground">
                              <Skeleton className="h-4 w-4 rounded-full bg-foreground/10" />
                              <Skeleton className="h-3 w-24 bg-foreground/10" />
                            </div>
                          ) }
                          <div
                            className={ `inline-flex w-fit max-w-full ${isUserPlaceholder ? 'bg-card/80' : 'bg-foreground/5'} rounded-2xl px-4 py-3` }
                          >
                            <div className="flex flex-col gap-2">
                              { bubbleWidths.map((width, lineIdx) => (
                                <Skeleton
                                  key={ `loading-msg-${index}-line-${lineIdx}` }
                                  className={ `h-3 ${isUserPlaceholder ? 'bg-foreground/20' : 'bg-foreground/10'} ${width}` }
                                />
                              )) }
                            </div>
                          </div>
                          <Skeleton className="h-3 w-16 bg-foreground/10" />
                        </div>
                      </div>
                    )
                  }) }
                </div>
              </div>
              <div className={`px-4 pb-4 pt-3`}>
                <div className="mx-auto w-full max-w-4xl">
                  <div className="rounded-xl border border-border/60 bg-card/60 p-4">
                    <Skeleton className="h-20 w-full bg-foreground/10" />
                    <div className="mt-3 flex items-center justify-between">
                      <Skeleton className="h-9 w-24 bg-foreground/10" />
                      <Skeleton className="h-9 w-16 bg-foreground/10" />
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        ) : showWelcomeScreen ? (
          <div className="flex flex-1 min-h-0 flex-col">
            <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-border/60 bg-background/95 px-6 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-border/60 text-default-base hover:bg-muted/30 dark:text-[#CFFAFE] dark:hover:text-[#CFFAFE] dark:[&_svg]:text-[#CFFAFE]" />
            </div>
            <div className="flex flex-1 flex-col items-center justify-center px-6 py-16">
              <div className="w-full max-w-3xl space-y-6">
                <div className="space-y-2 text-left">
                  <h1 className="theme-hero-text text-4xl font-semibold md:text-5xl">Hello,</h1>
                  <p className="theme-hero-text text-xl">What can I do for you today?</p>
                </div>
                { renderInputArea('welcome') }
              </div>
            </div>
          </div>
        ) : (
          <div className='h-full'>
            <ConversationHeader
              isEditingTitle={isEditingTitle}
              activeSessionTitle={activeSessionTitle}
              draftSessionTitle={draftSessionTitle}
              setDraftSessionTitle={setDraftSessionTitle}
              commitTitleEdit={commitSessionTitle}
              cancelTitleEdit={cancelSessionTitleEdit}
              sessionTitlePlaceholder={sessionTitlePlaceholder}
              messageStatusLabel={messageStatusLabel}
              titleInputRef={titleInputRef}
              titleInputSizerRef={titleInputSizerRef}
            />
            <div className="flex flex-1 h-[calc(100%-64px)] flex-col">
              <Conversation
                className="px-4 py-6 scrollbar-custom"
                contextRef={ conversationContextRef }
              >
                <ConversationContent className="mx-auto w-full max-w-4xl">
                  { store.messages.length === 0 && !store.historyLoading ? (
                    <ConversationEmptyState
                      icon={ <MessageSquare className="h-6 w-6 text-foreground" /> }
                      title="Start a conversation"
                      description="Messages will appear once you send a prompt."
                    />
                  ) : (
                    <MessageList
                      messages={ store.messages }
                      markdownExtractionMode={ markdownExtractionMode }
                      isLoading={ store.historyLoading }
                      defaultAgent={ activeSessionAgent }
                    />
                  ) }
                </ConversationContent>
                <ConversationScrollButton className="border-border/60 bg-card/70 text-foreground hover:bg-foreground/10" />
              </Conversation>
              { renderInputArea('chat') }
            </div>
          </div>
        ) }
      </SidebarInset>
    </>
  )
})