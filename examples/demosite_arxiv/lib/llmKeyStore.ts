export const LLM_KEYS_STORAGE_KEY = 'ii-commons-llm-keys'

export type LlmProviderId = 'gemini' | 'openai' | string

type KeySource = 'byok' | 'provisioned'

export interface StoredLlmKey {
  key: string
  source: KeySource
  updatedAt: number
}

export type LlmKeyStore = Record<LlmProviderId, StoredLlmKey>

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null

export const readLlmKeyStore = (): LlmKeyStore => {
  if (typeof window === 'undefined') {
    return {}
  }
  try {
    const raw = window.localStorage.getItem(LLM_KEYS_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (!isObject(parsed)) return {}

    const entries: Array<[LlmProviderId, StoredLlmKey]> = Object.entries(parsed).flatMap(([provider, value]) => {
      if (!isObject(value)) return []
      const maybeKey = value.key
      if (typeof maybeKey !== 'string' || !maybeKey.trim()) return []
      const source = value.source
      const updatedAt = value.updatedAt
      if (source !== 'byok' && source !== 'provisioned') return []
      if (typeof updatedAt !== 'number') return []
      return [[provider, { key: maybeKey, source, updatedAt }]]
    })

    return Object.fromEntries(entries)
  } catch {
    return {}
  }
}

export const writeLlmKeyStore = (store: LlmKeyStore): void => {
  if (typeof window === 'undefined') {
    return
  }
  try {
    window.localStorage.setItem(LLM_KEYS_STORAGE_KEY, JSON.stringify(store))
  } catch {
    // ignore storage failures (quota, private mode, etc.)
  }
}
