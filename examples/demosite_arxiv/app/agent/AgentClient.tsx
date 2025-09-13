'use client'

import { useEffect, useRef } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import ReactMarkdown from 'react-markdown'

type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
}

type A2APart = {
  kind: 'text'
  text: string
}

type A2AResponse = {
  id: string
  jsonrpc: string
  result: {
    kind: 'message'
    messageId: string
    parts: A2APart[]
    role: 'agent'
  }
}

interface GlobalWithCrypto {
  crypto?: {
    randomUUID?: () => string
    getRandomValues?: (array: Uint8Array) => Uint8Array
  }
}

function createId(): string {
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

export default observer(function AgentClient() {
  const store = useLocalObservable(() => ({
    messages: [] as ChatMessage[],
    input: '',
    loading: false,
  }))

  const endRef = useRef<HTMLDivElement | null>(null)
  const scrollToBottom = () => endRef.current?.scrollIntoView({ behavior: 'smooth' })
  useEffect(scrollToBottom, [store.messages.length, store.loading])

  // Auto-scroll during streaming
  const lastMessage = store.messages[store.messages.length - 1]
  const lastMessageContent = lastMessage?.content
  useEffect(() => {
    if (store.loading && store.messages.length > 0) {
      if (lastMessage?.role === 'assistant' && lastMessageContent) {
        scrollToBottom()
      }
    }
  }, [lastMessageContent, store.loading, lastMessage?.role, store.messages.length])

  const send = async () => {
    const text = store.input.trim()
    if (!text || store.loading) return
    const userMsg: ChatMessage = { id: createId(), role: 'user', content: text }
    store.messages.push(userMsg)
    store.input = ''
    store.loading = true

    // Create assistant message placeholder for streaming
    const assistantMsg: ChatMessage = {
      id: createId(),
      role: 'assistant',
      content: '',
    }
    store.messages.push(assistantMsg)
    const assistantIndex = store.messages.length - 1

    try {
      // Call a2a endpoint via our API route
      const resp = await fetch('/api/agent/a2a', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
        }),
      })

      if (!resp.ok) {
        const err = (await resp.json().catch(() => ({}))) as { error?: string }
        throw new Error(err.error || `Request failed: ${resp.status}`)
      }

      // Check if response is streaming
      const contentType = resp.headers.get('content-type')
      if (contentType?.includes('text/event-stream') || contentType?.includes('application/x-ndjson')) {
        // Handle streaming response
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
            buffer = lines.pop() || '' // Keep incomplete line in buffer

            for (const line of lines) {
              const trimmedLine = line.trim()
              if (!trimmedLine) continue


              // Handle different streaming formats
              if (trimmedLine.startsWith('data: ')) {
                // Server-Sent Events format
                const data = trimmedLine.slice(6)
                if (data === '[DONE]') break

                // Skip empty data lines
                if (!data) continue

                try {
                  const parsed = JSON.parse(data)

                  // Handle A2A JSON-RPC response format
                  if (parsed.result?.parts) {
                    const textParts = parsed.result.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                  // Handle direct text response
                  else if (parsed.text) {
                    store.messages[assistantIndex].content += parsed.text
                  }
                  // Handle A2A streaming format with nested result
                  else if (parsed.result?.message?.parts) {
                    const textParts = parsed.result.message.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                } catch (error) {
                  console.warn('Failed to parse SSE data:', data, 'Error:', error)
                  // If it's not valid JSON, treat as plain text
                  if (data && typeof data === 'string') {
                    store.messages[assistantIndex].content += data
                  }
                }
              } else if (trimmedLine.startsWith('{')) {
                // JSON Lines format
                try {
                  const parsed = JSON.parse(trimmedLine)

                  // Handle A2A JSON-RPC response format
                  if (parsed.result?.parts) {
                    const textParts = parsed.result.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                  // Handle direct text response
                  else if (parsed.text) {
                    store.messages[assistantIndex].content += parsed.text
                  }
                  // Handle A2A streaming format with nested result
                  else if (parsed.result?.message?.parts) {
                    const textParts = parsed.result.message.parts
                      .filter((part: A2APart) => part.kind === 'text')
                      .map((part: A2APart) => part.text)
                      .join('')

                    if (textParts) {
                      store.messages[assistantIndex].content += textParts
                    }
                  }
                } catch (error) {
                  console.warn('Failed to parse JSON line:', trimmedLine, 'Error:', error)
                }
              }
            }
          }
        } finally {
          reader.releaseLock()
        }
      } else {
        // Handle non-streaming JSON response
        const responseData = await resp.json() as A2AResponse
        console.log('A2A Response:', responseData)

        if (responseData.result && responseData.result.parts) {
          // Extract text content from A2A response
          const textParts = responseData.result.parts
            .filter((part: A2APart) => part.kind === 'text')
            .map((part: A2APart) => part.text)
            .join('')

          store.messages[assistantIndex].content = textParts || 'No response received'
        } else {
          store.messages[assistantIndex].content = 'No response received'
        }
      }

    } catch (e) {
      store.messages[assistantIndex].content = e instanceof Error ? e.message : 'Unknown error'
    } finally {
      store.loading = false
    }
  }

  return (
    <Card className="bg-card/80 backdrop-blur-xl border-border/50 p-4 md:p-6">
      <div className="flex flex-col gap-4 h-[70vh]">
        <div className="flex-1 overflow-y-auto space-y-3 pr-1">
          { store.messages.map(m => (
            <div key={ m.id } className={ m.role === 'user' ? 'text-right' : 'text-left' }>
              <div className={ `inline-block px-3 py-2 rounded-lg max-w-[85%] break-words ${m.role === 'user' ? 'bg-primary/20 text-primary-foreground/90' : 'bg-muted/40 text-foreground'
                }` }>
                { m.role === 'assistant' ? (
                  <div className="prose prose-sm max-w-none text-foreground prose-headings:text-foreground prose-p:text-foreground prose-strong:text-foreground prose-code:text-foreground prose-pre:bg-muted/20 prose-pre:text-foreground prose-blockquote:text-muted-foreground prose-blockquote:border-l-muted-foreground/30 prose-a:text-sky-blue prose-a:no-underline hover:prose-a:underline">
                    <ReactMarkdown
                      components={ {
                        a: ({ href, children, ...props }) => (
                          <a href={ href } target="_blank" rel="noopener noreferrer" { ...props }>
                            { children }
                          </a>
                        ),
                      } }
                    >
                      { m.content }
                    </ReactMarkdown>
                  </div>
                ) : (
                  <div className="whitespace-pre-wrap">
                    { m.content }
                  </div>
                ) }
              </div>
            </div>
          )) }
          { store.loading && (
            <div className="text-left">
              <div className="inline-block px-3 py-2 rounded-lg bg-muted/40 animate-pulse">Thinking…</div>
            </div>
          ) }
          <div ref={ endRef } />
        </div>
        <div className="flex gap-2">
          <Input
            value={ store.input }
            onChange={ (e) => (store.input = e.target.value) }
            placeholder="Ask me anything about arXiv papers..."
            onKeyDown={ (e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                send()
              }
            } }
          />
          <Button onClick={ send } disabled={ store.loading || !store.input.trim() }>
            Send
          </Button>
        </div>
      </div>
    </Card>
  )
})
