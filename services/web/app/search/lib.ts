import { Children, isValidElement, type ReactNode } from 'react'
import type { A2APart, GlobalWithCrypto, AgentKind } from './types'
import type { LlmProviderId } from '@/lib/llmKeyStore'

/**
 * Checks whether the given value is a non-null object.
 * Useful for narrowing unknown values before accessing properties.
 */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/**
 * Validates whether the value conforms to the A2A text part structure.
 * Ensures `kind` is 'text' and `text` is a string.
 */
export function isA2APartValue(value: unknown): value is A2APart {
  return (
    isRecord(value) &&
    (value as { kind?: unknown }).kind === 'text' &&
    typeof (value as { text?: unknown }).text === 'string'
  )
}

/**
 * Converts an unknown value to a list of A2A text parts.
 * Returns `null` when the input is not an array or contains no valid parts.
 */
export function toA2AParts(value: unknown): A2APart[] | null {
  if (!Array.isArray(value)) return null
  const filtered = value.filter(isA2APartValue)
  return filtered.length > 0 ? (filtered as A2APart[]) : null
}

/**
 * Recursively flattens React children into a robust plain text string.
 * Handles nested elements, strings, and numbers.
 */
export function extractMarkdownText(children: ReactNode): string {
  return Children.toArray(children)
    .map(child => {
      if (typeof child === 'string' || typeof child === 'number') {
        return String(child)
      }
      if (isValidElement(child)) {
        return extractMarkdownText(child.props.children)
      }
      return ''
    })
    .join('')
}

/**
 * Extracts a PubMed preview UUID from React children.
 * Traverses nested elements and inspects anchor `href` attributes to locate UUIDs.
 * Supports canonical paths like `/api/pubmed/md/<uuid>` and compact `/md/<uuid>`.
 * Returns `null` if no valid UUID is found.
 */
export function extractUuidFromChildren(children: ReactNode): string | null {
  const nodes = Children.toArray(children)
  for (const node of nodes) {
    if (isValidElement(node)) {
      const href: unknown = node.props?.href
      if (typeof href === 'string') {
        let m: RegExpMatchArray | null = null
        m = href.match(/\/api\/pubmed\/md\/([0-9a-fA-F-]{36})/)
        if (!m) m = href.match(/\/md\/([0-9a-fA-F-]{36})/)
        if (!m) m = href.match(/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})/)
        const uuid = m?.[1]
        if (uuid && isValidUuid(uuid)) return uuid
      }
      const sub = extractUuidFromChildren(node.props?.children)
      if (sub) return sub
    }
  }
  return null
}

/**
 * Extracts paper hash from markdown content. Returns the matched hash or null.
 */
export function extractPaperHash(content: string): string | null {
  const hashMatch = content.match(/Hash\s*:\s*([a-fA-F0-9]+)/i)
  if (!hashMatch) return null
  return hashMatch[1]
}

/**
 * Updates URL hash with topic parameter (#topic=...). Replaces browser history state.
 */
export function setTopicHashInUrl(topic: string | null | undefined): void {
  try {
    const url = new URL(window.location.href)
    const currentHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash
    const hashParams = new URLSearchParams(currentHash)
    if (topic && topic.trim()) {
      hashParams.set('topic', topic.trim())
    } else {
      hashParams.delete('topic')
    }
    const newHash = hashParams.toString()
    const newUrl = url.pathname + url.search + (newHash ? '#' + newHash : '')
    window.history.replaceState(null, '', newUrl)
  } catch { }
}

/**
 * Updates URL hash with message id (#mid=...). Triggers a scroll event when changed.
 */
export function setMidHashInUrl(messageId: string | null | undefined): void {
  try {
    const url = new URL(window.location.href)
    const currentHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash
    const hashParams = new URLSearchParams(currentHash)
    if (messageId && messageId.trim()) {
      hashParams.set('mid', messageId.trim())
    } else {
      hashParams.delete('mid')
    }
    const newHash = hashParams.toString()
    const newUrl = url.pathname + url.search + (newHash ? '#' + newHash : '')
    window.history.replaceState(null, '', newUrl)

    // Nudge scroll logic in case hash changed after render
    try {
      window.dispatchEvent(new Event('mid-scroll-request'))
    } catch { }
  } catch { }
}

/**
 * Reads message id from URL hash (#mid=...). Returns `null` when absent.
 */
export function getMidFromUrl(): string | null {
  try {
    const url = new URL(window.location.href)
    const hash = url.hash.startsWith('#') ? url.hash.slice(1) : ''
    const hashParams = new URLSearchParams(hash)
    const mid = hashParams.get('mid')
    const val = mid && mid.trim() ? mid.trim() : null

    return val
  } catch {
    return null
  }
}

/**
 * Generates a stable, unique identifier string.
 * Prefers `crypto.randomUUID()`; falls back to RFC4122 v4-like or timestamp+random.
 */
export function createId(): string {
  const g = (typeof globalThis !== 'undefined' ? (globalThis as unknown as GlobalWithCrypto) : {})
  try {
    if (g.crypto && typeof g.crypto.randomUUID === 'function') {
      return g.crypto.randomUUID()
    }
    if (g.crypto && typeof g.crypto.getRandomValues === 'function') {
      const buf = new Uint8Array(16)
      g.crypto.getRandomValues(buf)
      // RFC4122 v4 variant
      buf[6] = (buf[6] & 0x0f) | 0x40
      buf[8] = (buf[8] & 0x3f) | 0x80
      const toHex = (n: number) => n.toString(16).padStart(2, '0')
      const b = Array.from(buf, toHex).join('')
      return `${b.substring(0, 8)}-${b.substring(8, 12)}-${b.substring(12, 16)}-${b.substring(16, 20)}-${b.substring(20)}`
    }
  } catch { }
  return `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/**
 * Validates whether a string matches the RFC4122 UUID format.
 * Accepts versions 1–5 and correct variant bits; case-insensitive.
 */
export function isValidUuid(uuid: string): boolean {
  const uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
  return uuidRegex.test(uuid)
}

/**
 * Generates an RFC4122 v4 UUID string using browser crypto if available.
 * Falls back to `Math.random()` based generation when crypto APIs are absent.
 */
export function generateUuid(): string {
  const g = (typeof globalThis !== 'undefined' ? (globalThis as unknown as GlobalWithCrypto) : {})
  const cryptoObj = g.crypto
  try {
    if (cryptoObj?.randomUUID) return cryptoObj.randomUUID()
    if (cryptoObj?.getRandomValues) {
      const bytes = new Uint8Array(16)
      cryptoObj.getRandomValues(bytes)
      bytes[6] = (bytes[6] & 0x0f) | 0x40
      bytes[8] = (bytes[8] & 0x3f) | 0x80
      const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
    }
  } catch { }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const r = (Math.random() * 16) | 0
    const v = c === 'x' ? r : (r & 0x3) | 0x8
    return v.toString(16)
  })
}

/**
 * Infers `AgentKind` from a free-form string.
 * Looks for substrings like 'pubmed' or 'arxiv'.
 */
export const inferAgentKindFromString = (value: string): AgentKind | undefined => {
  const normalized = value.toLowerCase()
  if (normalized.includes('pubmed')) return 'pubmed'
  if (normalized.includes('arxiv')) return 'arxiv'
  return undefined
}

/**
 * Extracts an `AgentKind` from loosely typed session payloads.
 * Checks a set of common keys and tries to infer agent kind from strings.
 */
export const extractAgentKindFromSessionPayload = (session: unknown): AgentKind | undefined => {
  if (!isRecord(session)) return undefined
  const candidateKeys = ['agent', 'agent_id', 'agent_type', 'agent_slug', 'agentName', 'source', 'provider']
  for (const key of candidateKeys) {
    const raw = (session as Record<string, unknown>)[key]
    if (typeof raw === 'string') {
      const inferred = inferAgentKindFromString(raw)
      if (inferred) return inferred
    }
  }
  return undefined
}

/**
 * Internal mapping from provider id to auth header builder.
 * Each builder receives the raw token and returns a header object.
 */
const providerAuthHeaderBuilders: Record<string, (token: string) => Record<string, string>> = {
  gemini: token => ({ GEMINI_API_KEY: token }),
  openai: token => ({ Authorization: `Bearer ${token}` }),
}

/**
 * Builds HTTP headers required to authenticate against the selected LLM provider.
 * Returns an empty object if `provider` or `token` is missing.
 */
export const buildProviderAuthHeaders = (
  provider: LlmProviderId | undefined,
  token: string,
): Record<string, string> => {
  if (!provider || !token) {
    return {}
  }
  const builder = providerAuthHeaderBuilders[provider]
  if (builder) {
    return builder(token)
  }
  // Fallback to Bearer header for unknown providers
  return { Authorization: `Bearer ${token}` }
}