'use client'

import { makeAutoObservable, runInAction } from 'mobx'
import { api } from '@/lib/api'

export type AuthStatus = 'loading' | 'authenticated' | 'unauthenticated'

export interface AuthUser {
  sub: string
  email?: string
  name?: string
  picture?: string
}

export class AuthStore {
  status: AuthStatus = 'loading'
  user: AuthUser | null = null
  error: string | null = null
  initialized = false

  private refreshPromise: Promise<void> | null = null

  constructor() {
    makeAutoObservable(this, {}, { autoBind: true })
  }

  get isAuthenticated(): boolean {
    return this.status === 'authenticated'
  }

  get isLoading(): boolean {
    return this.status === 'loading'
  }

  async initialize(): Promise<void> {
    if (this.initialized) {
      if (this.refreshPromise) {
        await this.refreshPromise
      }
      return
    }
    this.initialized = true
    await this.refresh()
  }

  async refresh(): Promise<void> {
    if (this.refreshPromise) {
      return this.refreshPromise
    }

    this.refreshPromise = this.fetchAuthState().finally(() => {
      this.refreshPromise = null
    })

    return this.refreshPromise
  }

  login(): void {
    if (typeof window === 'undefined') return
    window.location.href = api.auth.login()
  }

  async logout(): Promise<void> {
    try {
      const response = await api.auth.logout()
      if (!response.ok) {
        const bodyText = await response.text().catch(() => '')
        console.error('AuthStore: logout failed', response.status, bodyText)
      }
    } catch (error) {
      console.error('AuthStore: logout request failed', error)
    } finally {
      runInAction(() => {
        this.user = null
        this.status = 'unauthenticated'
        this.error = null
      })
    }
  }

  private async fetchAuthState(): Promise<void> {
    runInAction(() => {
      if (!this.isAuthenticated) {
        this.status = 'loading'
      }
      this.error = null
    })

    try {
      const response = await api.auth.fetchUserInfo()

      if (!response.ok) {
        runInAction(() => {
          this.user = null
          this.status = 'unauthenticated'
          this.error = null
        })
        return
      }

      const data = await response.json().catch(() => ({}))
      const rawUser = (data as { user?: Partial<AuthUser> }).user

      if (rawUser?.sub) {
        runInAction(() => {
          this.user = {
            sub: rawUser.sub ?? '',
            email: rawUser.email,
            name: rawUser.name,
            picture: rawUser.picture,
          }
          this.status = 'authenticated'
          this.error = null
        })
      } else {
        runInAction(() => {
          this.user = null
          this.status = 'unauthenticated'
          this.error = null
        })
      }
    } catch (error) {
      console.error('AuthStore: failed to fetch auth state', error)
      runInAction(() => {
        this.user = null
        this.status = 'unauthenticated'
        this.error = 'Unable to determine authentication state.'
      })
    }
  }
}

export const authStore = new AuthStore()
