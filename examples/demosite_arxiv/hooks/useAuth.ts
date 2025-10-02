import { useCallback, useEffect, useRef, useState } from 'react'
import { clientEndpoints } from '@/lib/clientEndpoints'

type AuthStatus = 'loading' | 'authenticated' | 'unauthenticated'

type RawAuthResponse = {
  status?: string
  user?: {
    sub?: string
    email?: string
    name?: string
    picture?: string
  }
}

export interface AuthUser {
  sub: string
  email?: string
  name?: string
  picture?: string
}

export interface UseAuthResult {
  status: AuthStatus
  user: AuthUser | null
  isAuthenticated: boolean
  isLoading: boolean
  login: () => void
  logout: () => Promise<void>
  refresh: () => Promise<void>
  error: string | null
}

export function useAuth(): UseAuthResult {
  const [status, setStatus] = useState<AuthStatus>('loading')
  const [user, setUser] = useState<AuthUser | null>(null)
  const [error, setError] = useState<string | null>(null)
  const isFetchingRef = useRef(false)

  const fetchAuthState = useCallback(async () => {
    if (isFetchingRef.current) return

    isFetchingRef.current = true
    try {
      const response = await fetch(clientEndpoints.auth.me, {
        method: 'GET',
        credentials: 'include',
        headers: {
          accept: 'application/json',
        },
      })

      if (!response.ok) {
        setUser(null)
        setStatus('unauthenticated')
        setError(null)
        return
      }

      const data: RawAuthResponse = await response.json().catch(() => ({}))
      const rawUser = data.user

      if (rawUser?.sub) {
        setUser({
          sub: rawUser.sub,
          email: rawUser.email,
          name: rawUser.name,
          picture: rawUser.picture,
        })
        setStatus('authenticated')
        setError(null)
      } else {
        setUser(null)
        setStatus('unauthenticated')
      }
    } catch (err) {
      console.error('useAuth: failed to fetch auth state', err)
      setUser(null)
      setStatus('unauthenticated')
      setError('Unable to determine authentication state.')
    } finally {
      isFetchingRef.current = false
    }
  }, [])

  useEffect(() => {
    void fetchAuthState()
  }, [fetchAuthState])

  const login = useCallback(() => {
    window.location.href = clientEndpoints.auth.login
  }, [])

  const logout = useCallback(async () => {
    try {
      const response = await fetch(clientEndpoints.auth.logout, {
        method: 'POST',
        credentials: 'include',
      })

      if (!response.ok) {
        const bodyText = await response.text().catch(() => '')
        console.error('useAuth: logout failed', response.status, bodyText)
      }
    } catch (err) {
      console.error('useAuth: logout request failed', err)
    } finally {
      setUser(null)
      setStatus('unauthenticated')
    }
  }, [])

  return {
    status,
    user,
    isAuthenticated: status === 'authenticated',
    isLoading: status === 'loading',
    login,
    logout,
    refresh: fetchAuthState,
    error,
  }
}
