import { useCallback } from 'react'
import { runInAction } from 'mobx'
import { api } from '@/lib/api'
import { buildProviderAuthHeaders, createId, isRecord, toA2AParts } from '../lib'
import type { A2APart, AgentKind, ChatMessage, A2AStreamEvent, A2AResponse } from '../types'
import type { LlmProviderId } from '@/lib/llmKeyStore'

type StoreShape = {
  messages: ChatMessage[]
  input: string
  loading: boolean
  historyLoading: boolean
  sessionId: string | null
}

const TERMINAL_TASK_STATES = [
  'TASK_STATE_COMPLETED',
  'TASK_STATE_CANCELED',
  'TASK_STATE_FAILED',
  'TASK_STATE_REJECTED',
]

/**
 * 判断是否为 Agent 内部状态消息（不应展示给用户）。
 * 例如推理状态、工具调用日志等。
 */
function isInternalAgentText(text: string): boolean {
  const trimmed = text.trim()
  return (
    trimmed === 'Reasoning about the request.' ||
    trimmed === 'Finished reasoning.' ||
    /^Running .* via .*$/.test(trimmed) ||
    /^Finished .* via .*$/.test(trimmed)
  )
}

function classifyStatus(text: string): { phase: 'thinking' | 'tool'; label: string } | null {
  const trimmed = text.trim()
  if (trimmed === 'Finished reasoning.' || /^Finished .* via .*$/.test(trimmed)) {
    return null
  }
  if (trimmed === 'Reasoning about the request.') {
    return { phase: 'thinking', label: trimmed }
  }
  if (/^Running .* via .*$/.test(trimmed)) {
    return { phase: 'tool', label: trimmed }
  }
  return null
}

function extractMessageFromDataParts(parts: unknown): string | null {
  const arr = Array.isArray(parts) ? parts : null
  if (!arr) return null
  for (const part of arr) {
    if (isRecord(part) && isRecord(part.data)) {
      const msg = part.data.message
      if (typeof msg === 'string') return msg
    }
  }
  return null
}

function extractTextFromParts(candidate: unknown): string | null {
  const parts = toA2AParts(candidate)
  if (!parts) return null
  return parts
    .filter((part: A2APart) => typeof part.text === 'string')
    .map((part: A2APart) => part.text)
    .join('')
}

export function useA2AStream(params: {
  store: StoreShape
  activeProvider: LlmProviderId
  activeKey: string
  addOrUpdateSession: (sessionId: string, name?: string, agent?: AgentKind) => void
  handleTopicUpdate: (topic: string) => void
  scrollToBottom: (options?: any) => void
  clearMidAnchor: () => void
  textareaRef: React.RefObject<HTMLTextAreaElement | null>
  lastLoadedSessionRef: React.MutableRefObject<string | null>
  expectedUrlSessionIdRef: React.MutableRefObject<string | null>
  activeAgent: AgentKind
}) {
  const {
    store,
    activeProvider,
    activeKey,
    addOrUpdateSession,
    handleTopicUpdate,
    scrollToBottom,
    clearMidAnchor,
    textareaRef,
    lastLoadedSessionRef,
    expectedUrlSessionIdRef,
    activeAgent,
  } = params

  const send = useCallback(async (overrideText?: string) => {
    const a2aEndpoint = api.a2a.unified()
    const rawText = overrideText ?? store.input
    const text = rawText.trim()
    if (!text || store.loading) return

    if (!store.sessionId) {
      const newSessionId = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2)
      runInAction(() => {
        store.sessionId = newSessionId
      })
      lastLoadedSessionRef.current = newSessionId
      addOrUpdateSession(newSessionId, undefined, activeAgent)
      const url = new URL(window.location.href)
      url.searchParams.set('sid', newSessionId)
      expectedUrlSessionIdRef.current = newSessionId
      try { window.history.replaceState(null, '', url.pathname + url.search) } catch {}
    }

    const userMsg: ChatMessage = { id: createId(), role: 'user', content: text, created_at: new Date().toISOString() }
    runInAction(() => {
      store.historyLoading = false
      store.messages.push(userMsg)
      store.input = ''
    })
    clearMidAnchor()
    scrollToBottom({ animation: 'smooth' })

    if (typeof window !== 'undefined') {
      window.requestAnimationFrame(() => {
        const textarea = textareaRef.current
        if (textarea) {
          textarea.style.height = 'auto'
        }
      })
    }

    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, undefined, activeAgent)
    }

    const authToken = activeKey

    runInAction(() => {
      store.loading = true
    })

    const streamSid = store.sessionId || null

    const assistantMsg: ChatMessage = {
      id: createId(),
      role: 'assistant',
      content: 'Processing...',
      agent: activeAgent,
      created_at: new Date().toISOString(),
    }
    const assistantMsgId = assistantMsg.id
    let assistantIndex = -1
    runInAction(() => {
      store.messages.push(assistantMsg)
      assistantIndex = store.messages.length - 1
    })
    clearMidAnchor()

    const updateAssistantStatus = (
      status: { phase: 'thinking' | 'tool'; label: string },
    ) => {
      runInAction(() => {
        if (streamSid && store.sessionId !== streamSid) return
        let index = store.messages.findIndex(m => m.id === assistantMsgId)
        if (index === -1) index = assistantIndex
        if (index < 0 || index >= store.messages.length) return
        const target = store.messages[index]
        if (!target || target.role !== 'assistant') return
        if (target.content !== 'Processing...') return
        assistantIndex = index
        store.messages[index] = { ...target, status }
      })
    }

    const clearAssistantStatus = () => {
      runInAction(() => {
        if (streamSid && store.sessionId !== streamSid) return
        let index = store.messages.findIndex(m => m.id === assistantMsgId)
        if (index === -1) index = assistantIndex
        if (index < 0 || index >= store.messages.length) return
        const target = store.messages[index]
        if (!target || target.role !== 'assistant') return
        if (!target.status) return
        assistantIndex = index
        store.messages[index] = { ...target, status: null }
      })
    }

    const updateAssistantContent = (
      incoming: string,
      isFinal: boolean,
      appendChunk = false,
    ) => {
      if (!incoming) return
      let finalContent = ''
      runInAction(() => {
        if (streamSid && store.sessionId !== streamSid) {
          return
        }
        let index = store.messages.findIndex(m => m.id === assistantMsgId)
        if (index === -1) index = assistantIndex
        if (index < 0 || index >= store.messages.length) {
          return
        }
        clearAssistantStatus()
        const target = store.messages[index]
        if (!target || target.role !== 'assistant') {
          return
        }
        const current = target.content
        let nextContent: string
        if (appendChunk && current !== 'Processing...') {
          nextContent = current + incoming
        } else if (
          isFinal ||
          current === 'Processing...' ||
          incoming.startsWith(current)
        ) {
          nextContent = incoming
        } else {
          nextContent = current + incoming
        }
        const sanitized = nextContent
          .replace(/Change topic to:[^\r\n]*/gi, '')
          .replace(/^\s*-\s*Article ID:[^\r\n]*$/gim, '')
          .trimStart()
        finalContent = sanitized.length > 0 ? sanitized : nextContent
        assistantIndex = index
        store.messages[index] = {
          ...target,
          content: finalContent,
        }
      })
      if (isFinal) {
        const topicMatch = incoming.match(/Change topic to:\s*([^\r\n]+)/i)
        if (topicMatch) {
          const topic = topicMatch[1].trim()
          if (topic) {
            handleTopicUpdate(topic)
          }
        }
      }
    }

    const applyParsedStreamingPayload = (parsed: unknown) => {
      if (!parsed || !isRecord(parsed)) return
      // 后端 SSE 数据包在 JSON-RPC 2.0 响应的 result 字段内
      const rpcResult = (parsed as { result?: unknown }).result
      const event = isRecord(rpcResult)
        ? (rpcResult as A2AStreamEvent)
        : (parsed as A2AStreamEvent)

      let textFromEvent: string | null = null
      let isFinal = false

      if (event.statusUpdate) {
        const status = event.statusUpdate.status
        if (status) {
          textFromEvent = extractTextFromParts(status.message?.parts)
          if (status.state && TERMINAL_TASK_STATES.includes(status.state)) {
            isFinal = true
          }
        }
        if (textFromEvent) {
          if (isInternalAgentText(textFromEvent)) {
            const nextStatus = classifyStatus(textFromEvent)
            if (nextStatus) {
              updateAssistantStatus(nextStatus)
              return
            }
            // 只有明确的完成态才清除占位；delta 等非完成态内部文本直接忽略
            const t = textFromEvent.trim()
            if (t === 'Finished reasoning.' || /^Finished .* via .*$/.test(t)) {
              clearAssistantStatus()
            }
            return
          }
          updateAssistantContent(textFromEvent, isFinal)
        }
        return
      } else if (event.message) {
        textFromEvent = extractTextFromParts(event.message.parts)
        isFinal = true
        if (textFromEvent) {
          clearAssistantStatus()
          updateAssistantContent(textFromEvent, isFinal)
        }
        return
      } else if (event.artifactUpdate) {
        const update = event.artifactUpdate
        const artifact = update.artifact
        if (artifact?.artifactId === 'answer' || artifact?.name === 'answer') {
          textFromEvent = extractTextFromParts(artifact.parts)
          clearAssistantStatus()
          updateAssistantContent(
            textFromEvent || '',
            Boolean(update.lastChunk),
            Boolean(update.append),
          )
          return
        } else if (artifact?.name === 'tool') {
          const toolMessage = extractMessageFromDataParts(artifact.parts)
          if (toolMessage) {
            const status = classifyStatus(toolMessage)
            if (status) {
              updateAssistantStatus(status)
            }
          }
          return
        }
      } else if (event.task) {
        const task = event.task as Record<string, unknown> | undefined
        const status = task?.status as Record<string, unknown> | undefined
        textFromEvent = extractTextFromParts((status?.message as Record<string, unknown>)?.parts)
        if (status?.state && typeof status.state === 'string' && TERMINAL_TASK_STATES.includes(status.state)) {
          isFinal = true
        }
        if (textFromEvent) {
          clearAssistantStatus()
          updateAssistantContent(textFromEvent, isFinal)
        }
        return
      }
    }

    try {
      const jsonrpcRequest = {
        jsonrpc: '2.0',
        method: 'SendStreamingMessage',
        params: {
          message: {
            message_id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
            context_id: store.sessionId,
            role: 'ROLE_USER',
            parts: [{ text }],
          },
          configuration: {
            returnImmediately: false,
            acceptedOutputModes: ['text/plain', 'application/json', 'text/markdown'],
          },
        },
        id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
      }
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream, application/json',
        'A2A-Version': '1.0',
        ...buildProviderAuthHeaders(activeProvider, authToken ?? ''),
      }
      const resp = await fetch(a2aEndpoint, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify(jsonrpcRequest),
      })
      if (!resp.ok) {
        const err = (await resp.json().catch(() => ({}))) as { error?: string; detail?: string }
        throw new Error(err.error || err.detail || `Request failed: ${resp.status}`)
      }
      const contentType = resp.headers.get('content-type')
      if (contentType?.includes('text/event-stream') || contentType?.includes('application/x-ndjson')) {
        const reader = resp.body?.getReader()
        if (!reader) {
          throw new Error('No response body')
        }
        const decoder = new TextDecoder()
        let buffer = ''
        try {
          while (true) {
            const { done, value } = await reader.read()
            if (done) break
            buffer += decoder.decode(value, { stream: true })
            const lines = buffer.split('\n')
            buffer = lines.pop() || ''
            for (const line of lines) {
              const trimmedLine = line.trim()
              if (!trimmedLine) continue
              if (trimmedLine.startsWith('data: ')) {
                const data = trimmedLine.slice(6)
                if (data === '[DONE]') break
                if (!data) continue
                try {
                  const parsed = JSON.parse(data)
                  applyParsedStreamingPayload(parsed)
                } catch {
                  if (data && typeof data === 'string') {
                    updateAssistantContent(data, false)
                  }
                }
              } else if (trimmedLine.startsWith('{')) {
                try {
                  const parsed = JSON.parse(trimmedLine)
                  applyParsedStreamingPayload(parsed)
                } catch {}
              }
            }
          }
        } finally {
          reader.releaseLock()
        }
      } else {
        const responseData = await resp.json() as A2AResponse
        const textFromResult = extractTextFromParts(responseData.result?.message?.parts)
        runInAction(() => {
          store.messages[assistantIndex].content = textFromResult || 'No response received'
        })
      }
    } catch (e) {
      runInAction(() => {
        store.messages[assistantIndex].content = e instanceof Error ? e.message : 'Unknown error'
      })
    } finally {
      runInAction(() => {
        store.loading = false
      })
      clearAssistantStatus()
    }
  }, [store, activeProvider, activeKey, addOrUpdateSession, handleTopicUpdate, scrollToBottom, clearMidAnchor, textareaRef, lastLoadedSessionRef, expectedUrlSessionIdRef, activeAgent])

  return { send }
}
