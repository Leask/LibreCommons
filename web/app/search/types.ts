/**
 * Represents a part in the A2A 1.0 protocol.
 * Text parts carry a textual payload directly in the `text` field.
 */
export type A2APart = {
  text?: string
  data?: unknown
  url?: string
}

/**
 * Supported agent identifiers used across the search client.
 */
export type AgentKind = 'iic'

/**
 * Represents a single chat message in the conversation.
 */
export type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  agent?: AgentKind
  kind?: 'loginPrompt'
  created_at?: string
  status?: { phase: 'thinking' | 'tool'; label: string } | null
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
export type SessionFetchStatus = 'idle' | 'loading'

/**
 * A2A 1.0 message structure (protobuf JSON mapping, camelCase fields).
 */
export type A2AMessage = {
  messageId?: string
  contextId?: string
  taskId?: string
  role?: string
  parts?: A2APart[]
}

/**
 * A2A 1.0 task status structure.
 */
export type A2ATaskStatus = {
  state?: string
  message?: A2AMessage
}

/**
 * A2A 1.0 status update event (streaming).
 */
export type A2AStatusUpdate = {
  taskId?: string
  contextId?: string
  status?: A2ATaskStatus
}

/**
 * A2A 1.0 artifact payload used for streamed answer chunks and tool events.
 */
export type A2AArtifact = {
  artifactId?: string
  name?: string
  parts?: A2APart[]
}

/**
 * A2A 1.0 artifact update event (streaming).
 */
export type A2AArtifactUpdate = {
  taskId?: string
  contextId?: string
  artifact?: A2AArtifact
  append?: boolean
  lastChunk?: boolean
}

/**
 * A2A 1.0 streaming event wrapper.
 * The server yields one of statusUpdate, message, task, or artifactUpdate.
 */
export type A2AStreamEvent = {
  statusUpdate?: A2AStatusUpdate
  message?: A2AMessage
  task?: unknown
  artifactUpdate?: A2AArtifactUpdate
}

/**
 * Non-streaming A2A 1.0 response shape.
 */
export type A2AResponse = {
  id: string
  jsonrpc: string
  result?: {
    message?: A2AMessage
    task?: unknown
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
