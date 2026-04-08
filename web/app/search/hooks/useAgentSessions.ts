import { useCallback, useEffect } from 'react'
import { runInAction } from 'mobx'
import { api } from '@/lib/api'
import { setTopicHashInUrl, isValidUuid, createId } from '../lib'
import type { AgentKind, ChatMessage, SessionItem, SessionFetchStatus } from '../types'

type StoreShape = {
  messages: ChatMessage[]
  input: string
  loading: boolean
  sessionId: string | null
  sessions: SessionItem[]
  historyLoading: boolean
  sessionsLoading: boolean
  sessionFetchState: Map<string, SessionFetchStatus>
}

export function useAgentSessions(params: {
  store: StoreShape
  sessionStorageKey: string
  activeAgent: AgentKind
  lastLoadedSessionRef: React.MutableRefObject<string | null>
  expectedUrlSessionIdRef: React.MutableRefObject<string | null>
}) {
  const { store, sessionStorageKey, activeAgent, lastLoadedSessionRef, expectedUrlSessionIdRef } = params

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
    } catch {}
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
        const newSession: SessionItem = {
          id: sessionId,
          name: name || '',
          touched_at: now,
          agent: agent ?? activeAgent,
        }
        store.sessions.unshift(newSession)
        sessionsModified = true
      }
      if (store.sessions.length > 50) {
        const keptSessions = store.sessions.slice(0, 50)
        const removedSessions = store.sessions.slice(50)
        store.sessions = keptSessions
        for (const removed of removedSessions) {
          store.sessionFetchState.delete(removed.id)
        }
        sessionsModified = true
      }
    })
    if (sessionsModified) {
      saveSessions(store.sessions)
    }
  }, [store, saveSessions, activeAgent])

  const loadSession = useCallback(async (sessionId: string) => {
    if (!isValidUuid(sessionId)) return
    const existingSession = store.sessions.find(s => s.id === sessionId)
    const sessionAgent: AgentKind = activeAgent
    const fetchState = store.sessionFetchState.get(sessionId)
    const isFetchInFlight = fetchState === 'loading'
    lastLoadedSessionRef.current = sessionId
    const prevSid = store.sessionId
    runInAction(() => {
      store.sessionId = sessionId
      store.historyLoading = true
      store.messages = []
      if (prevSid && prevSid !== sessionId) {
        store.sessionFetchState.set(prevSid, 'idle')
      }
    })
    addOrUpdateSession(sessionId, existingSession?.name, sessionAgent)
    if (isFetchInFlight) {
      return
    }
    runInAction(() => {
      store.sessionFetchState.set(sessionId, 'loading')
    })
    let nextFetchState: SessionFetchStatus = 'idle'
    let nextHistoryLoading = false
    try {
      const resp = await api.session.fetchSessionById(sessionId)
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
          history?: Array<{ user_message?: string; agent_message?: string; created_at?: string }>
        }
        if (lastLoadedSessionRef.current !== sessionId) {
          nextFetchState = 'idle'
          nextHistoryLoading = store.historyLoading
          return
        }
        const history = Array.isArray(data.history) ? data.history : []
        const restored: ChatMessage[] = []
        for (const h of history) {
          const u = (h.user_message || '').trim()
          const a = (h.agent_message || '').trim()
          const createdAt = h.created_at
          if (u) restored.push({ id: createId(), role: 'user', content: u, created_at: createdAt })
          if (a) restored.push({ id: createId(), role: 'assistant', content: a, agent: sessionAgent, created_at: createdAt })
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
        store.historyLoading = nextHistoryLoading
        store.sessionFetchState.set(sessionId, nextFetchState)
      })
    }
  }, [store, addOrUpdateSession, lastLoadedSessionRef, activeAgent])

  const selectSession = useCallback((sessionId: string) => {
    if (lastLoadedSessionRef.current === sessionId) {
      return
    }
    loadSession(sessionId)
    runInAction(() => {
      store.input = ''
      store.loading = false
    })
    const url = new URL(window.location.href)
    url.searchParams.set('sid', sessionId)
    expectedUrlSessionIdRef.current = sessionId
    try { window.history.pushState(null, '', url.pathname + url.search) } catch {}
  }, [loadSession, store, lastLoadedSessionRef, expectedUrlSessionIdRef])

  const deleteSession = useCallback((sessionId: string) => {
    let updatedSessions: SessionItem[] = []
    runInAction(() => {
      store.sessions = store.sessions.filter(s => s.id !== sessionId)
      updatedSessions = store.sessions.slice()
    })
    saveSessions(updatedSessions)
    runInAction(() => {
      store.sessionFetchState.delete(sessionId)
    })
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
        try { window.history.replaceState(null, '', url.pathname + url.search) } catch {}
      } else {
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
        try { window.history.replaceState(null, '', newUrl) } catch {}
        expectedUrlSessionIdRef.current = null
        setTopicHashInUrl('')
      }
    }
  }, [store, saveSessions, loadSession, expectedUrlSessionIdRef])

  useEffect(() => {
    const storedSessions = loadSessions()
    runInAction(() => {
      store.sessions = storedSessions
      sortSessions()
      store.sessionsLoading = false
    })
  }, [store, loadSessions, sortSessions])

  return { addOrUpdateSession, loadSession, selectSession, deleteSession }
}
