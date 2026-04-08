import { useEffect } from 'react'
import { runInAction } from 'mobx'
import { setTopicHashInUrl, isValidUuid } from '../lib'

type StoreShape = {
  sessionId: string | null
  loading: boolean
  historyLoading: boolean
  messages: unknown[]
}

export function useSessionUrlSync(params: {
  store: StoreShape
  searchParams: URLSearchParams
  loadSession: (sid: string) => void
  lastLoadedSessionRef: React.MutableRefObject<string | null>
  expectedUrlSessionIdRef: React.MutableRefObject<string | null>
}) {
  const { store, searchParams, loadSession, lastLoadedSessionRef, expectedUrlSessionIdRef } = params

  useEffect(() => {
    const urlSessionId = searchParams.get('sid')
    if (expectedUrlSessionIdRef.current && urlSessionId !== expectedUrlSessionIdRef.current) {
      return
    }
    if (expectedUrlSessionIdRef.current && urlSessionId === expectedUrlSessionIdRef.current) {
      expectedUrlSessionIdRef.current = null
    }
    if (urlSessionId && isValidUuid(urlSessionId)) {
      if (store.loading) {
        return
      }
      if (lastLoadedSessionRef.current !== urlSessionId) {
        lastLoadedSessionRef.current = urlSessionId
        loadSession(urlSessionId)
      }
      return
    }
    if (!store.sessionId && !lastLoadedSessionRef.current) {
      runInAction(() => {
        ;(store as any).historyLoading = false
        store.sessionId = null
      })
      setTopicHashInUrl('')
    }
  }, [searchParams, loadSession, expectedUrlSessionIdRef, lastLoadedSessionRef, store])

  useEffect(() => {
    if (store.sessionId) {
      const url = new URL(window.location.href)
      const currentSid = url.searchParams.get('sid')
      if (currentSid !== store.sessionId) {
        url.searchParams.set('sid', store.sessionId)
        expectedUrlSessionIdRef.current = store.sessionId
        try { window.history.replaceState(null, '', url.pathname + url.search) } catch {}
      }
    }
  }, [store.sessionId, expectedUrlSessionIdRef])

  useEffect(() => {
    const onPopState = () => {
      try {
        const url = new URL(window.location.href)
        const urlSid = url.searchParams.get('sid')
        if (store.loading) {
          return
        }
        if (urlSid && isValidUuid(urlSid)) {
          if (lastLoadedSessionRef.current !== urlSid) {
            lastLoadedSessionRef.current = urlSid
            loadSession(urlSid)
          }
        } else {
          runInAction(() => {
            ;(store as any).historyLoading = false
            store.sessionId = null
            ;(store as any).messages = []
          })
          setTopicHashInUrl('')
        }
      } catch {}
    }
    window.addEventListener('popstate', onPopState)
    return () => {
      window.removeEventListener('popstate', onPopState)
    }
  }, [loadSession, store, lastLoadedSessionRef])
}
