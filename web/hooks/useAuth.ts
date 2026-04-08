'use client'

import { useContext, useEffect } from 'react'
import { useObserver } from 'mobx-react-lite'
import { AuthStoreContext } from '@/components/providers/AuthProvider'
import type { AuthStatus, AuthUser } from '@/lib/stores/authStore'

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
  const store = useContext(AuthStoreContext)

  if (!store) {
    throw new Error('useAuth must be used within an <AuthProvider>')
  }

  useEffect(() => {
    void store.initialize().catch(error => {
      console.error('useAuth: failed to initialize auth store', error)
    })
  }, [store])

  return useObserver(() => ({
    status: store.status,
    user: store.user,
    isAuthenticated: store.isAuthenticated,
    isLoading: store.isLoading,
    login: store.login,
    logout: store.logout,
    refresh: store.refresh,
    error: store.error,
  }))
}
