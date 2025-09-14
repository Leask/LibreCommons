'use client'

import { useEffect, useRef, useState } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Avatar } from '@/components/ui/avatar'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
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

// Extract paper hash from markdown content
function extractPaperHash(content: string): string | null {
  // Look for Hash: xxxxxxxxxxxxxxxxxxxxxxxxxxxxx pattern in the content
  // Allow for spaces around the colon and flexible whitespace
  // Match alphanumeric characters (including lowercase letters)
  const hashMatch = content.match(/Hash\s*:\s*([a-fA-F0-9]+)/);
  if (!hashMatch) return null;

  return hashMatch[1];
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
      content: 'Processing...',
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
    <div className="relative">
      {/* Sci-fi background effects */ }
      <div className="absolute inset-0 bg-gradient-to-br from-slate-900 via-purple-900 to-slate-900 rounded-2xl opacity-20"></div>
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top_right,_var(--tw-gradient-stops))] from-cyan-500/20 via-transparent to-transparent rounded-2xl"></div>
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_bottom_left,_var(--tw-gradient-stops))] from-purple-500/20 via-transparent to-transparent rounded-2xl"></div>

      {/* Animated grid pattern */ }
      <div className="absolute inset-0 opacity-10">
        <div className="absolute inset-0 bg-[linear-gradient(rgba(0,212,255,0.1)_1px,transparent_1px),linear-gradient(90deg,rgba(0,212,255,0.1)_1px,transparent_1px)] bg-[size:20px_20px]"></div>
      </div>

      {/* Custom scrollbar styles */ }
      <style jsx global>{ `
        .scrollbar-hide {
          -ms-overflow-style: none;
          scrollbar-width: none;
        }
        .scrollbar-hide::-webkit-scrollbar {
          display: none;
        }
      `}</style>

      <Card className="relative bg-card/90 backdrop-blur-xl border-2 border-cyan-500/20 shadow-2xl shadow-cyan-500/10 p-6 md:p-8 rounded-2xl">
        <div className="flex flex-col gap-6 h-[70vh]">

          <div className="flex-1 overflow-y-auto space-y-4 pr-2">
            { store.messages.map(m => (
              <div key={ m.id } className={ `flex gap-3 ${m.role === 'user' ? 'flex-row-reverse' : 'flex-row'}` }>
                {/* Avatar */ }
                <div className="flex-shrink-0">
                  <Avatar
                    variant={ m.role === 'user' ? 'user' : 'agent' }
                    size="md"
                    className={ m.role === 'user' ? 'shadow-lg shadow-orange-500/20' : 'shadow-lg shadow-cyan-500/20' }
                  />
                </div>

                {/* Message bubble */ }
                <div className={ `flex flex-col max-w-[75%] ${m.role === 'user' ? 'items-end' : 'items-start'}` }>
                  <div className={ `
                    px-4 py-3 rounded-2xl shadow-lg backdrop-blur-sm border
                    ${m.role === 'user'
                      ? 'bg-gradient-to-br from-orange-500/20 to-pink-500/20 text-orange-100 border-orange-400/30 shadow-orange-500/10'
                      : 'bg-gradient-to-br from-cyan-500/20 to-blue-500/20 text-cyan-100 border-cyan-400/30 shadow-cyan-500/10'
                    }
                  ` }>
                    { m.role === 'assistant' ? (
                      m.content === 'Processing...' ? (
                        <div className="flex items-center gap-2">
                          <div className="flex space-x-1">
                            <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce"></div>
                            <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.1s' } }></div>
                            <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.2s' } }></div>
                          </div>
                          <span className="text-sm text-cyan-100">Processing...</span>
                        </div>
                      ) : (
                        <div className="prose prose-sm max-w-none prose-headings:text-cyan-100 prose-p:text-cyan-100 prose-strong:text-cyan-50 prose-code:text-cyan-200 prose-code:bg-cyan-900/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-cyan-900/30 prose-pre:text-cyan-100 prose-pre:border prose-pre:border-cyan-400/20 prose-blockquote:text-cyan-200 prose-blockquote:border-l-cyan-400/50 prose-a:text-cyan-300 prose-a:no-underline hover:prose-a:underline prose-ul:text-cyan-100 prose-ol:text-cyan-100 prose-li:text-cyan-100 prose-ul:marker:text-cyan-300 prose-ol:marker:text-cyan-300">
                          <ReactMarkdown
                            components={ {
                              a: ({ href, children, ...props }) => (
                                <a href={ href } target="_blank" rel="noopener noreferrer" { ...props }>
                                  { children }
                                </a>
                              ),
                              p: ({ children, ...props }) => {
                                // Convert children to string for hash extraction
                                const text = Array.isArray(children)
                                  ? children.join('')
                                  : (children?.toString() || '');

                                const hash = extractPaperHash(text);

                                // Check if this paragraph contains "Hash:" and has hash
                                if (text.includes('Hash:') && hash) {
                                  return (
                                    <div>
                                      <ScrollableThumbnails
                                        hash={ hash }
                                        paperTitle={ 'Paper Preview' }
                                        maxThumbnails={ 8 }
                                      />
                                    </div>
                                  );
                                }

                                return <p { ...props }>{ children }</p>;
                              },
                              li: ({ children, ...props }) => {
                                // Convert children to string for hash extraction
                                const text = Array.isArray(children)
                                  ? children.join('')
                                  : (children?.toString() || '');

                                const hash = extractPaperHash(text);

                                // Check if this list item contains "Hash:" and has hash
                                if (text.includes('Hash:') && hash) {
                                  console.log('🔍 LI: Found Hash in list item:', hash);

                                  // Create a wrapper component that checks if first thumbnail exists
                                  const ThumbnailWrapper = () => {
                                    const [hasThumbnails, setHasThumbnails] = useState<boolean | null>(null);

                                    useEffect(() => {
                                      console.log('🖼️ ThumbnailWrapper: Starting thumbnail check for hash:', hash);
                                      const thumbnailUrl = `https://s3.jhuo.ca/testing-01/arxiv_thumbs/${hash.substring(0, 2)}/${hash}/thumbnail_page_01.jpg`;
                                      console.log('🖼️ ThumbnailWrapper: Checking URL:', thumbnailUrl);

                                      // Check if first thumbnail exists
                                      const firstThumbnail = new window.Image();
                                      firstThumbnail.onload = () => {
                                        console.log('✅ ThumbnailWrapper: First thumbnail loaded successfully');
                                        console.log('🖼️ ThumbnailWrapper: Image dimensions:', firstThumbnail.naturalWidth, 'x', firstThumbnail.naturalHeight);

                                        // Check if the image has valid dimensions (not 0x0 or very small)
                                        if (firstThumbnail.naturalWidth > 0 && firstThumbnail.naturalHeight > 0 &&
                                          firstThumbnail.naturalWidth > 10 && firstThumbnail.naturalHeight > 10) {
                                          console.log('✅ ThumbnailWrapper: Valid thumbnail dimensions detected');
                                          setHasThumbnails(true);
                                        } else {
                                          console.log('❌ ThumbnailWrapper: Invalid thumbnail dimensions, treating as no thumbnail');
                                          setHasThumbnails(false);
                                        }
                                      };
                                      firstThumbnail.onerror = () => {
                                        console.log('❌ ThumbnailWrapper: First thumbnail failed to load');
                                        setHasThumbnails(false);
                                      };
                                      firstThumbnail.src = thumbnailUrl;

                                      return () => {
                                        firstThumbnail.onload = null;
                                        firstThumbnail.onerror = null;
                                      };
                                    }, []); // Empty dependency array since hash is from outer scope

                                    console.log('🖼️ ThumbnailWrapper: hasThumbnails state:', hasThumbnails);

                                    if (hasThumbnails === false) {
                                      console.log('🚫 ThumbnailWrapper: No thumbnails, returning null');
                                      return null; // Don't render anything if no thumbnails
                                    }

                                    if (hasThumbnails === null) {
                                      console.log('⏳ ThumbnailWrapper: Still checking, showing loading');
                                      return <div className="flex justify-center py-2">
                                        <div className="w-3 h-3 border border-cyan-400 border-t-transparent rounded-full animate-spin" />
                                      </div>;
                                    }

                                    console.log('✅ ThumbnailWrapper: Has thumbnails, rendering ScrollableThumbnails');
                                    return (
                                      <ScrollableThumbnails
                                        hash={ hash }
                                        paperTitle={ 'Paper Preview' }
                                        maxThumbnails={ 8 }
                                      />
                                    );
                                  };

                                  // Return the ThumbnailWrapper directly instead of wrapping in li
                                  // The ThumbnailWrapper will handle returning null when no thumbnails
                                  console.log('📝 LI: Returning ThumbnailWrapper directly');
                                  return <ThumbnailWrapper />;
                                }

                                return <li { ...props }>{ children }</li>;
                              },
                            } }
                          >
                            { m.content }
                          </ReactMarkdown>
                        </div>
                      )
                    ) : (
                      <div className="whitespace-pre-wrap text-orange-100">
                        { m.content }
                      </div>
                    ) }
                  </div>

                  {/* Timestamp */ }
                  <div className={ `text-xs text-muted-foreground mt-1 ${m.role === 'user' ? 'text-right' : 'text-left'}` }>
                    { new Date().toLocaleTimeString() }
                  </div>
                </div>
              </div>
            )) }

            <div ref={ endRef } />
          </div>

          {/* Enhanced input area */ }
          <div className="border-t border-cyan-500/20 pt-4">
            <div className="flex gap-3">
              <div className="flex-1 relative">
                <Input
                  value={ store.input }
                  onChange={ (e) => (store.input = e.target.value) }
                  placeholder="Ask me anything about arXiv papers..."
                  className="bg-card/50 border-cyan-400/30 focus:border-cyan-400 focus:ring-cyan-400/20 rounded-xl pr-12"
                  onKeyDown={ (e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault()
                      send()
                    }
                  } }
                />
                <div className="absolute right-3 top-1/2 transform -translate-y-1/2">
                  <div className="w-2 h-2 bg-cyan-400 rounded-full animate-pulse"></div>
                </div>
              </div>
              <Button
                onClick={ send }
                disabled={ store.loading || !store.input.trim() }
                className="bg-gradient-to-r from-cyan-500 to-blue-600 hover:from-cyan-600 hover:to-blue-700 text-white border-0 shadow-lg shadow-cyan-500/25 rounded-xl px-6"
              >
                <svg className="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={ 2 } d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8" />
                </svg>
                Send
              </Button>
            </div>
          </div>
        </div>
      </Card >
    </div >
  )
})
