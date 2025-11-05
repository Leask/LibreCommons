/**
 * Represents a text segment in the A2A protocol.
 * Each part carries a textual payload identified by `kind: 'text'`.
 */
export type A2APart = {
  kind: 'text'
  text: string
}

/**
 * Supported agent identifiers used across the search client.
 */
export type AgentKind = 'arxiv' | 'pubmed'

/**
 * Represents a single chat message in the conversation.
 */
export type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  agent?: AgentKind
  kind?: 'loginPrompt'
}

/**
 * Summary of a conversation session stored locally.
 */
export type SessionItem = {
  id: string
  name: string
  touched_at: number
  agent?: AgentKind
}

/**
 * Fetch state for loading session history.
 */
export type SessionFetchStatus = 'idle' | 'loading' | 'loaded'

/**
 * Loose container for parts arrays in streaming payloads.
 */
export type PartContainer = {
  parts?: unknown
}

/**
 * Structured result payload for streaming responses.
 */
export interface StreamResultPayload extends PartContainer {
  final?: boolean
  message?: PartContainer
  status?: {
    message?: PartContainer
  }
}

/**
 * Top-level streaming payload wrapper.
 */
export interface StreamPayload {
  result?: StreamResultPayload
  text?: unknown
}

/**
 * Non-streaming A2A response shape.
 */
export type A2AResponse = {
  id: string
  jsonrpc: string
  result: {
    parts?: A2APart[]
    message?: {
      parts?: A2APart[]
    }
    status?: {
      message?: {
        parts?: A2APart[]
      }
    }
  }
}

/**
 * Partial typing for `globalThis.crypto` used by `createId` helper.
 */
export interface GlobalWithCrypto {
  crypto?: {
    randomUUID?: () => string
    getRandomValues?: (array: Uint8Array) => Uint8Array
  }
}

/**
 * Props for the AgentClient component.
 */
export type AgentClientProps = {
  a2aEndpoint?: string
  sessionStorageKey?: string
}