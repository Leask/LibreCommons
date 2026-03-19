'use client'

import React, { createContext, useContext, useMemo } from 'react'
import { authStore, AuthStore } from '@/lib/stores/authStore'

export const AuthStoreContext = createContext<AuthStore | null>(null)

interface AuthProviderProps {
  children: React.ReactNode
}

export function AuthProvider({ children }: AuthProviderProps): React.JSX.Element {
  const store = useMemo(() => authStore, [])

  return (
    <AuthStoreContext.Provider value={store}>
      {children}
    </AuthStoreContext.Provider>
  )
}

export function useAuthStore(): AuthStore {
  const store = useContext(AuthStoreContext)
  if (!store) {
    throw new Error('useAuthStore must be used within an <AuthProvider>')
  }
  return store
}
