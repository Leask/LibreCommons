export const LLM_KEYS_STORAGE_KEY = 'ii-commons-llm-keys'

export type LlmProviderId = 'azure_openai' | 'openai' | string

type KeySource = 'byok' | 'provisioned'

export interface StoredLlmKey {
  key: string
  source: KeySource
  updatedAt: number
}

export type LlmKeyStore = Record<LlmProviderId, StoredLlmKey>

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null

export const normalizeLlmKeyStore = (store: LlmKeyStore): LlmKeyStore => {
  const entries: Array<[LlmProviderId, StoredLlmKey]> = Object.entries(store).flatMap(([provider, value]) => {
    if (!value || typeof value !== 'object') return []
    const key = typeof value.key === 'string' ? value.key.trim() : ''
    if (!key) return []
    const source = value.source
    if (source !== 'byok' && source !== 'provisioned') return []
    const updatedAt = typeof value.updatedAt === 'number' ? value.updatedAt : Date.now()
    return [[provider, { key, source, updatedAt }]]
  })

  return Object.fromEntries(entries)
}

export const readLlmKeyStore = (): LlmKeyStore => {
  if (typeof window === 'undefined') {
    return {}
  }
  try {
    const raw = window.localStorage.getItem(LLM_KEYS_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!isObject(parsed)) return {}

    return normalizeLlmKeyStore(parsed as LlmKeyStore)
  } catch {
    return {}
  }
}

export const writeLlmKeyStore = (store: LlmKeyStore): void => {
  if (typeof window === 'undefined') {
    return
  }
  try {
    const normalized = normalizeLlmKeyStore(store)
    if (Object.keys(normalized).length === 0) {
      window.localStorage.removeItem(LLM_KEYS_STORAGE_KEY)
      return
    }
    window.localStorage.setItem(LLM_KEYS_STORAGE_KEY, JSON.stringify(normalized))
  } catch {
    // ignore storage failures (quota, private mode, etc.)
  }
}
