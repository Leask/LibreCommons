import { Children, isValidElement, type ReactNode } from 'react'
import type { A2APart, GlobalWithCrypto } from './types'
import type { LlmProviderId } from '@/lib/llmKeyStore'

/**
 * Checks whether the given value is a non-null object.
 * Useful for narrowing unknown values before accessing properties.
 */
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/**
 * Validates whether the value conforms to the A2A 1.0 text part structure.
 * In 1.0, text parts are identified by the presence of a string `text` field.
 */
export function isA2APartValue(value: unknown): value is A2APart {
  return (
    isRecord(value) &&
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
        return extractMarkdownText((child.props as { children?: ReactNode }).children)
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
      const props = node.props as { href?: unknown; children?: ReactNode }
      const href = props.href
      if (typeof href === 'string') {
        let m: RegExpMatchArray | null = null
        m = href.match(/\/api\/pubmed\/md\/([0-9a-fA-F-]{36})/)
        if (!m) m = href.match(/\/md\/([0-9a-fA-F-]{36})/)
        if (!m) m = href.match(/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})/)
        const uuid = m?.[1]
        if (uuid && isValidUuid(uuid)) return uuid
      }
      const sub = extractUuidFromChildren(props.children)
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
    const currentTopic = hashParams.get('topic')
    const nextTopic = topic?.trim() || null

    if (currentTopic === nextTopic) return

    if (nextTopic) {
      hashParams.set('topic', nextTopic)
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
    const currentMid = hashParams.get('mid')
    const nextMid = messageId?.trim() || null

    if (currentMid === nextMid) return

    if (nextMid) {
      hashParams.set('mid', nextMid)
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
 * Internal mapping from provider id to auth header builder.
 * Each builder receives the raw token and returns a header object.
 */
const providerAuthHeaderBuilders: Record<string, (token: string) => Record<string, string>> = {
  azure_openai: token => ({ AZURE_OPENAI_API_KEY: token }),
  openai: token => ({ OPENAI_API_KEY: token }),
}

function documentReferenceLink(id: string): string {
  const encoded = encodeURIComponent(id).replace(/%3A/gi, ':')
  return `[${id}](/documents/${encoded})`
}

/**
 * Converts bare document reference identifiers found in markdown text into
 * clickable markdown links. Supported formats (matching the backend unified ID spec):
 *
 *   arXiv:xxxx.xxxxx
 *   PMCID:PMCxxxxxxxxx
 *   PMID:xxxxxxxx
 *   DOI:xx.xxxx/xxxxx
 *   Policy:US-CA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
 *   Policy:US-TX:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
 *   Policy:US-WA:xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
 *
 * References wrapped in backticks are also converted (backticks removed).
 * Already-linked references (inside `[...](...)`) are left untouched.
 */
export function enrichDocumentReferences(content: string): string {
  // 1. Protect existing markdown links [text](url) with placeholders.
  // The regex supports nested square brackets in link text and balanced
  // parentheses in the URL, so GPT-generated links like
  // [arXiv:2303.07909 [cs.CV]](/documents/arXiv:2303.07909) are preserved.
  const placeholders: { token: string; original: string }[] = []
  let protectedContent = content.replace(
    /\[((?:[^\[\]]|\[(?:[^\[\]]|\[[^\]]*\])*\])*)\]\(([^)]*(?:\([^)]*\)[^()]*)*)\)/g,
    (match) => {
      const token = `\x00LINK${placeholders.length}\x00`
      placeholders.push({ token, original: match })
      return token
    },
  )

  // 2. Replace backtick-wrapped references (remove backticks and convert to links)
  protectedContent = protectedContent.replace(
    /`arXiv:\d{4}\.\d{4,5}(?:v\d+)?`/gi,
    (m) => {
      const id = m.slice(1, -1)
      return documentReferenceLink(id)
    },
  )
  protectedContent = protectedContent.replace(
    /`PMCID:PMC\d+`/gi,
    (m) => {
      const id = m.slice(1, -1)
      return documentReferenceLink(id)
    },
  )
  protectedContent = protectedContent.replace(
    /`PMID:\d+`/gi,
    (m) => {
      const id = m.slice(1, -1)
      return documentReferenceLink(id)
    },
  )
  protectedContent = protectedContent.replace(
    /`DOI:[^\s`]+`/gi,
    (m) => {
      const id = m.slice(1, -1)
      return documentReferenceLink(id)
    },
  )
  protectedContent = protectedContent.replace(
    /`Policy:[A-Z]{2,4}(?:-[A-Z0-9]+)*:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`/gi,
    (m) => {
      const id = m.slice(1, -1)
      return documentReferenceLink(id)
    },
  )

  // 3. Replace bare references in plain text
  protectedContent = protectedContent.replace(
    /\barXiv:\d{4}\.\d{4,5}(?:v\d+)?\b/gi,
    (m) => documentReferenceLink(m),
  )
  protectedContent = protectedContent.replace(
    /\bPMCID:PMC\d+\b/gi,
    (m) => documentReferenceLink(m),
  )
  protectedContent = protectedContent.replace(
    /\bPMID:\d+\b/gi,
    (m) => documentReferenceLink(m),
  )
  protectedContent = protectedContent.replace(
    /\bDOI:[^\s,)\]]+\b/gi,
    (m) => documentReferenceLink(m),
  )
  protectedContent = protectedContent.replace(
    /\bPolicy:[A-Z]{2,4}(?:-[A-Z0-9]+)*:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi,
    (m) => documentReferenceLink(m),
  )

  // 4. Restore protected links
  let result = protectedContent
  for (const { token, original } of placeholders) {
    result = result.replace(token, original)
  }

  // 5. Flatten accidentally nested markdown links.
  // If GPT already output [id](url) and the bare-reference replacer
  // wrapped it again, we end up with [[id](url)](url2). Collapse
  // back to the inner link.
  result = result.replace(
    /\[(\[[^\]]+\]\([^)]+\))\]\(([^)]+)\)/g,
    '$1',
  )

  return result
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
