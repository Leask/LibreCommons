import { useCallback, useEffect, useRef } from 'react'
import { getMidFromUrl, setMidHashInUrl } from '../lib'

export function useMidAnchorScroll(messagesLength: number) {
  const midScrollAttemptRef = useRef<number>(0)
  const midScrolledRef = useRef<boolean>(false)
  const midRetryTimeoutRef = useRef<number | null>(null)
  const midEarlyAttemptTimeoutRef = useRef<number | null>(null)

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
      if (midScrollAttemptRef.current < 20) {
        midScrollAttemptRef.current += 1
        if (midRetryTimeoutRef.current) {
          clearTimeout(midRetryTimeoutRef.current)
        }
        midRetryTimeoutRef.current = window.setTimeout(() => {
          attemptScrollToMid()
        }, 50)
      }
    } catch {}
    return false
  }, [])

  useEffect(() => {
    const handler = () => {
      if (!midScrolledRef.current) {
        attemptScrollToMid()
      }
    }
    window.addEventListener('mid-scroll-request', handler)
    return () => window.removeEventListener('mid-scroll-request', handler)
  }, [attemptScrollToMid])

  useEffect(() => {
    return () => {
      if (midRetryTimeoutRef.current) {
        clearTimeout(midRetryTimeoutRef.current)
      }
      if (midEarlyAttemptTimeoutRef.current) {
        clearTimeout(midEarlyAttemptTimeoutRef.current)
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
    } catch {}
  }, [])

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
    if (messagesLength === 0) return
    try {
      const mid = getMidFromUrl()
      if (mid && !midScrolledRef.current) {
        void attemptScrollToMid()
      }
    } catch {}
  }, [messagesLength, attemptScrollToMid])

  return { clearMidAnchor }
}

