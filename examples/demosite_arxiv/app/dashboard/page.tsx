'use client'

import { useCallback, useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { useAuth } from '@/hooks/useAuth'
import { clientEndpoints } from '@/lib/clientEndpoints'

interface ApiKeyRecord {
  id: string
  key_prefix?: string
  created_at?: string
  last_used_at?: string
  raw?: unknown
}

const toIsoString = (value?: string) => {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString()
}

const parseApiKeys = (payload: unknown): ApiKeyRecord[] => {
  if (!payload || typeof payload !== 'object') {
    return []
  }

  const extractRecord = (item: unknown): ApiKeyRecord | null => {
    if (!item || typeof item !== 'object') {
      if (typeof item === 'string') {
        return { id: item, raw: item }
      }
      return null
    }

    const maybeId =
      (item as { id?: unknown; api_key?: unknown; key_id?: unknown }).id ??
      (item as { api_key?: unknown }).api_key ??
      (item as { key_id?: unknown }).key_id
    const id = typeof maybeId === 'string' ? maybeId : undefined
    if (!id) {
      return null
    }
    const key_prefix = typeof (item as { key_prefix?: unknown }).key_prefix === 'string' ? (item as { key_prefix: string }).key_prefix : undefined
    const created_at = typeof (item as { created_at?: unknown }).created_at === 'string' ? (item as { created_at: string }).created_at : undefined
    const last_used_at = typeof (item as { last_used_at?: unknown }).last_used_at === 'string' ? (item as { last_used_at: string }).last_used_at : undefined

    return {
      id,
      key_prefix,
      created_at,
      last_used_at,
      raw: item,
    }
  }

  const candidateArrays = [
    (payload as { api_keys?: unknown }).api_keys,
    (payload as { keys?: unknown }).keys,
    payload,
  ]

  for (const candidate of candidateArrays) {
    if (Array.isArray(candidate)) {
      const parsed = candidate
        .map(extractRecord)
        .filter((record): record is ApiKeyRecord => Boolean(record))
      if (parsed.length > 0) {
        return parsed
      }
    }
  }

  return []
}

export default function DashboardPage(): JSX.Element {
  const router = useRouter()
  const { isAuthenticated, isLoading: authLoading, login } = useAuth()
  const [apiKeys, setApiKeys] = useState<ApiKeyRecord[]>([])
  const [apiKeyError, setApiKeyError] = useState<string | null>(null)
  const [isFetchingKeys, setIsFetchingKeys] = useState(false)
  const [deletingKeyId, setDeletingKeyId] = useState<string | null>(null)
  const [isCreatingKey, setIsCreatingKey] = useState(false)
  const [createdKeySecret, setCreatedKeySecret] = useState<string | null>(null)

  const fetchApiKeys = useCallback(async () => {
    if (!isAuthenticated) {
      setApiKeys([])
      return
    }

    setIsFetchingKeys(true)
    setApiKeyError(null)
    
    try {
      const response = await fetch(clientEndpoints.auth.apiKeys, {
        method: 'GET',
        credentials: 'include',
        headers: {
          accept: 'application/json',
        },
      })

      if (!response.ok) {
        const bodyText = await response.text().catch(() => '')
        throw new Error(bodyText || `Failed to load API keys (${response.status})`)
      }

      const payload = await response.json().catch(() => null)
      const parsed = parseApiKeys(payload ?? {})
      setApiKeys(parsed)
    } catch (error) {
      console.error('Dashboard: failed to fetch API keys', error)
      setApiKeyError('Unable to load API keys right now. Please try again.')
      setApiKeys([])
    } finally {
      setIsFetchingKeys(false)
    }
  }, [isAuthenticated])

  useEffect(() => {
    if (isAuthenticated) {
      void fetchApiKeys()
    }
  }, [isAuthenticated, fetchApiKeys])

  const handleCreateApiKey = useCallback(async () => {
    if (!isAuthenticated || isCreatingKey) return
    setIsCreatingKey(true)
    setApiKeyError(null)
    try {
      const response = await fetch(clientEndpoints.auth.apiKeys, {
        method: 'POST',
        credentials: 'include',
        headers: {
          accept: 'application/json',
        },
      })

      if (!response.ok) {
        const bodyText = await response.text().catch(() => '')
        throw new Error(bodyText || `Failed to create API key (${response.status})`)
      }

      const payload = await response.json().catch(() => null)
      const secret = typeof (payload as { api_key?: unknown })?.api_key === 'string'
        ? (payload as { api_key: string }).api_key
        : null

      if (secret) {
        setCreatedKeySecret(secret)
      } else {
        setApiKeyError('API key created, but the secret was not returned. Please copy it from the response logs.')
      }

      await fetchApiKeys()
    } catch (error) {
      console.error('Dashboard: failed to create API key', error)
      setApiKeyError('Unable to create a new API key. Please try again.')
    } finally {
      setIsCreatingKey(false)
    }
  }, [fetchApiKeys, isAuthenticated, isCreatingKey])

  const hasApiKeys = apiKeys.length > 0

  const apiKeyList = useMemo(() => (
    <div className="flex flex-col divide-y divide-white/10">
      {apiKeys.map((key) => (
        <div key={key.id} className="flex flex-col gap-2 py-3">
          <div className="flex flex-col gap-2 text-xs text-cyan-100/80 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
            <div className="flex flex-wrap items-center gap-3">
              <div className="flex items-center gap-2">
                <span className="font-semibold uppercase tracking-wide text-cyan-200/80">Prefix</span>
                <span className="font-mono text-sm text-white">{key.key_prefix || '—'}</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="font-semibold uppercase tracking-wide text-cyan-200/80">Created</span>
                <span>{toIsoString(key.created_at)}</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="font-semibold uppercase tracking-wide text-cyan-200/80">Last Used</span>
                <span>{toIsoString(key.last_used_at)}</span>
              </div>
            </div>
            <Button
              variant="destructive"
              size="sm"
              className="self-start sm:self-center"
              disabled={deletingKeyId === key.id}
              onClick={() => {
                void (async () => {
                  if (!isAuthenticated || deletingKeyId) return
                  setDeletingKeyId(key.id)
                  setApiKeyError(null)
                  try {
                    const deleteUrl = clientEndpoints.build(
                      clientEndpoints.prefix.auth,
                      'api-keys',
                      encodeURIComponent(key.id),
                    )
                    const response = await fetch(deleteUrl, {
                      method: 'DELETE',
                      credentials: 'include',
                      headers: {
                        accept: 'application/json',
                      },
                    })

                    if (!response.ok) {
                      const bodyText = await response.text().catch(() => '')
                      throw new Error(bodyText || `Failed to delete API key (${response.status})`)
                    }

                    setApiKeys(prev => prev.filter(candidate => candidate.id !== key.id))
                  } catch (error) {
                    console.error('Dashboard: failed to delete API key', error)
                    setApiKeyError('Unable to delete the API key. Please try again.')
                  } finally {
                    setDeletingKeyId(null)
                  }
                })()
              }}
            >
              {deletingKeyId === key.id ? 'Deleting…' : 'Delete'}
            </Button>
          </div>
        </div>
      ))}
    </div>
  ), [apiKeys, deletingKeyId, isAuthenticated])

  return (
    <main className="min-h-screen bg-[#101917] text-cyan-100">
      <div className="mx-auto flex max-w-5xl flex-col gap-8 px-6 py-16">
        <div className="flex items-center justify-between gap-4">
          <div className="space-y-1">
            <h1 className="text-3xl font-semibold text-white">Dashboard</h1>
            <p className="text-sm text-cyan-100/70">
              Manage your service API keys and local LLM configuration.
            </p>
          </div>
          <Button variant="outline" onClick={() => router.back()} className="border-white/20 text-cyan-100 hover:bg-white/10">
            Back
          </Button>
        </div>

        <section className="grid gap-6 md:grid-cols-2">
          <Card className="border border-white/10 bg-[#101917] text-cyan-100">
            <CardHeader className="space-y-3">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                <div className="space-y-1">
                  <CardTitle className="text-white">API Keys</CardTitle>
                  <CardDescription className="text-cyan-100/70">
                    Keys issued by the II-Commons backend. Keep them secret and rotate regularly.
                  </CardDescription>
                </div>
                <div className="flex gap-2">
                  <Button
                    variant="default"
                    size="sm"
                    className="bg-cyan-500 text-black hover:bg-cyan-400"
                    onClick={() => handleCreateApiKey()}
                    disabled={!isAuthenticated || isCreatingKey}
                  >
                    {isCreatingKey ? 'Creating…' : 'Create API Key'}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => fetchApiKeys()}
                    disabled={!isAuthenticated || isFetchingKeys}
                  >
                    {isFetchingKeys ? 'Refreshing…' : 'Refresh'}
                  </Button>
                </div>
              </div>
            </CardHeader>
            <CardContent>
              {authLoading ? (
                <div className="space-y-3">
                  {Array.from({ length: 3 }).map((_, index) => (
                    <Skeleton key={`api-key-skeleton-${index}`} className="h-14 w-full bg-white/10" />
                  ))}
                </div>
              ) : !isAuthenticated ? (
                <div className="flex flex-col items-start gap-3 text-sm text-cyan-100/80">
                  <p>You need to sign in to view server-issued API keys.</p>
                  <Button onClick={login} variant="secondary" className="bg-white/10 text-white hover:bg-white/20">
                    Log in
                  </Button>
                </div>
              ) : isFetchingKeys && !hasApiKeys ? (
                <div className="space-y-3">
                  {Array.from({ length: 2 }).map((_, index) => (
                    <Skeleton key={`api-key-loading-${index}`} className="h-16 w-full bg-white/10" />
                  ))}
                </div>
              ) : apiKeyError ? (
                <div className="rounded-lg border border-red-500/40 bg-red-500/10 p-4 text-sm text-red-200">
                  {apiKeyError}
                </div>
              ) : hasApiKeys ? (
                apiKeyList
              ) : (
                <div className="rounded-lg border border-white/10 p-6 text-sm text-cyan-100/70">
                  No API keys found for your account yet.
                </div>
              )}
            </CardContent>
          </Card>

      <Card className="border border-white/10 bg-[#101917] text-cyan-100">
        <CardHeader>
          <CardTitle className="text-white">Local LLM Keys</CardTitle>
          <CardDescription className="text-cyan-100/70">
            Manage Bring-Your-Own-Key credentials stored in this browser. Feature coming soon.
              </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="rounded-lg border border-dashed border-white/20 p-6 text-sm text-cyan-100/60">
            We’re preparing tooling for viewing, rotating, and deleting local LLM keys. Stay tuned!
          </div>
        </CardContent>
      </Card>
    </section>
  </div>
      <Dialog
        open={Boolean(createdKeySecret)}
        onOpenChange={(open) => {
          if (!open) {
            setCreatedKeySecret(null)
          }
        }}
      >
        <DialogContent className="border border-white/10 bg-[#101917] text-cyan-100">
          <DialogHeader>
            <DialogTitle className="text-white">New API Key</DialogTitle>
            <DialogDescription className="text-cyan-100/70">
              Copy this secret key now. You will not be able to retrieve it again after closing.
            </DialogDescription>
          </DialogHeader>
          <div className="rounded-md border border-white/20 bg-[#0b1412] p-4">
            <code className="block select-all break-all font-mono text-sm text-white">
              {createdKeySecret ?? ''}
            </code>
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="secondary"
              className="bg-white/10 text-white hover:bg-white/20"
              onClick={() => setCreatedKeySecret(null)}
            >
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </main>
  )
}
