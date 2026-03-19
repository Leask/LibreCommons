import { useCallback } from 'react'
import { runInAction } from 'mobx'
import { api } from '@/lib/api'
import { buildProviderAuthHeaders, createId, isRecord, toA2AParts } from '../lib'
import type { A2APart, AgentKind, ChatMessage, StreamPayload, StreamResultPayload, A2AResponse } from '../types'
import type { LlmProviderId } from '@/lib/llmKeyStore'

type StoreShape = {
  messages: ChatMessage[]
  input: string
  loading: boolean
  historyLoading: boolean
  sessionId: string | null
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

    const updateAssistantContent = (incoming: string, isFinal: boolean) => {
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
        const target = store.messages[index]
        if (!target || target.role !== 'assistant') {
          return
        }
        const current = target.content
        let nextContent: string
        if (isFinal || current === 'Processing...' || incoming.startsWith(current)) {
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

    const appendTextFromParts = (parts: A2APart[], isFinal: boolean) => {
      if (!parts || !parts.length) return
      const textParts = parts
        .filter((part: A2APart) => part.kind === 'text')
        .map((part: A2APart) => part.text)
        .join('')
      if (!textParts) return
      updateAssistantContent(textParts, isFinal)
    }

    const applyParsedStreamingPayload = (parsed: unknown) => {
      if (!parsed || !isRecord(parsed)) return
      const payload = parsed as StreamPayload
      const result = payload.result as StreamResultPayload | undefined
      const isFinal = Boolean(result?.final)
      const appendFromUnknown = (candidate: unknown): boolean => {
        if (candidate === undefined || candidate === null) {
          return false
        }
        const parts = toA2AParts(candidate)
        if (!parts) return false
        appendTextFromParts(parts, isFinal)
        return true
      }
      if (result) {
        const appended =
          appendFromUnknown(result.parts) ||
          appendFromUnknown(result.message?.parts) ||
          appendFromUnknown(result.status?.message?.parts)
        if (appended) {
          return
        }
      }
      if (typeof payload.text === 'string' && payload.text) {
        updateAssistantContent(payload.text, isFinal)
        return
      }
    }

    try {
      const jsonrpcRequest = {
        jsonrpc: '2.0',
        method: 'message/stream',
        params: {
          message: {
            kind: 'message',
            role: 'user',
            parts: [{ kind: 'text', text }],
            message_id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
            context_id: store.sessionId,
          },
          configuration: {
            blocking: false,
            accepted_output_modes: ['text/plain', 'application/json', 'text/markdown'],
          },
        },
        id: (globalThis as { crypto?: { randomUUID?: () => string } }).crypto?.randomUUID?.() || Math.random().toString(36).slice(2),
      }
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream, application/json',
        ...buildProviderAuthHeaders(activeProvider, authToken ?? ''),
      }
      const resp = await fetch(a2aEndpoint, {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify(jsonrpcRequest),
      })
      if (!resp.ok) {
        const err = (await resp.json().catch(() => ({}))) as { error?: string }
        throw new Error(err.error || `Request failed: ${resp.status}`)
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
        const result = responseData.result as StreamResultPayload | undefined
        const extractText = (candidate: unknown): string | null => {
          const parts = toA2AParts(candidate)
          if (!parts) return null
          return parts
            .filter((part: A2APart) => part.kind === 'text')
            .map((part: A2APart) => part.text)
            .join('')
        }
        const textFromResult =
          extractText(result?.parts) ??
          extractText(result?.message?.parts) ??
          extractText(result?.status?.message?.parts)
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
    }
  }, [store, activeProvider, activeKey, addOrUpdateSession, handleTopicUpdate, scrollToBottom, clearMidAnchor, textareaRef, lastLoadedSessionRef, expectedUrlSessionIdRef, activeAgent])

  return { send }
}
