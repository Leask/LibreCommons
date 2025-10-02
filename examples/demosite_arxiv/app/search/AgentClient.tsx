'use client'

import { Children, isValidElement, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentPropsWithoutRef, type ReactNode } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { FileText, HeartPulse, Edit, Trash2, HelpCircle, KeyRound, LogOut, Ellipsis, type LucideIcon } from 'lucide-react'
import { autorun, runInAction } from 'mobx'
import { useRouter, useSearchParams } from 'next/navigation'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import Image from 'next/image'
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarFooter,
  SidebarInset,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarRail,
  SidebarTrigger,
} from '@/components/ui/sidebar'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
import { Skeleton } from '@/components/ui/skeleton'
import { useAuth } from '@/hooks/useAuth'
import { clientEndpoints } from '@/lib/clientEndpoints'
import {
  readLlmKeyStore,
  writeLlmKeyStore,
  type LlmProviderId,
  type LlmKeyStore,
  type StoredLlmKey,
} from '@/lib/llmKeyStore'
import ReactMarkdown from 'react-markdown'

type AgentKind = 'arxiv' | 'pubmed'

const agentDisplayMeta: Record<AgentKind, { label: string; Icon: LucideIcon }> = {
  arxiv: { label: 'arXiv Agent', Icon: FileText },
  pubmed: { label: 'PubMed Agent', Icon: HeartPulse },
}

type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  agent?: AgentKind
  kind?: 'loginPrompt'
}

type SessionItem = {
  id: string
  name: string
  touched_at: number
  agent?: AgentKind
}

type SessionFetchStatus = 'idle' | 'loading' | 'loaded'

type A2APart = {
  kind: 'text'
  text: string
}

type PartContainer = {
  parts?: unknown
}

interface StreamResultPayload extends PartContainer {
  final?: boolean
  message?: PartContainer
  status?: {
    message?: PartContainer
  }
}

interface StreamPayload {
  result?: StreamResultPayload
  text?: unknown
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null

const isA2APartValue = (value: unknown): value is A2APart =>
  isRecord(value) && value.kind === 'text' && typeof value.text === 'string'

const toA2AParts = (value: unknown): A2APart[] | null => {
  if (!Array.isArray(value)) return null
  const filtered = value.filter(isA2APartValue)
  return filtered.length > 0 ? filtered : null
}

const defaultMarkdownText = (children: ReactNode): string => {
  if (Array.isArray(children)) {
    return (children as unknown[]).join('')
  }
  return ((children as unknown as string | undefined)?.toString() || '')
}

const robustMarkdownText = (children: ReactNode): string => {
  return Children.toArray(children)
    .map(child => {
      if (typeof child === 'string' || typeof child === 'number') {
        return String(child)
      }
      if (isValidElement(child)) {
        return robustMarkdownText(child.props.children)
      }
      return ''
    })
    .join('')
}

const PRESET_QUESTIONS: Record<AgentKind, string[]> = {
  arxiv: [
    'What are the latest arXiv papers on diffusion models?',
    'Show me arXiv research on large language models for science.',
    'Find arXiv papers about graph neural networks for chemistry.',
  ],
  pubmed: [
    'Find PubMed studies about Alzheimer\'s disease biomarkers.',
    'What are the latest PubMed trials on mRNA vaccines?',
    'Show PubMed reviews on CRISPR gene editing safety.',
  ],
}

type A2AResponse = {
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

// Update or set topic in URL hash as #topic=...
function setTopicHashInUrl(topic: string | null | undefined) {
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

// Update or set targeted message id in URL hash as #mid=...
function setMidHashInUrl(messageId: string | null | undefined) {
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

function getMidFromUrl(): string | null {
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

// Extract paper hash from markdown content
function extractPaperHash(content: string): string | null {
  // Look for Hash: xxxxxxxxxxxxxxxxxxxxxxxxxxxxx pattern in the content
  // Allow for spaces around the colon and flexible whitespace
  // Match alphanumeric characters (including lowercase letters)
  const hashMatch = content.match(/Hash\s*:\s*([a-fA-F0-9]+)/i);
  if (!hashMatch) return null;

  return hashMatch[1];
}

const inferAgentKindFromString = (value: string): AgentKind | undefined => {
  const normalized = value.toLowerCase()
  if (normalized.includes('pubmed')) return 'pubmed'
  if (normalized.includes('arxiv')) return 'arxiv'
  return undefined
}

const extractAgentKindFromSessionPayload = (session: unknown): AgentKind | undefined => {
  if (!isRecord(session)) return undefined
  const candidateKeys = ['agent', 'agent_id', 'agent_type', 'agent_slug', 'agentName', 'source', 'provider']
  for (const key of candidateKeys) {
    const raw = session[key]
    if (typeof raw === 'string') {
      const inferred = inferAgentKindFromString(raw)
      if (inferred) return inferred
    }
  }
  return undefined
}


// MessageList component - using MobX observer instead of React.memo
const MessageList = observer(function MessageList({
  messages,
  endRef,
  bottomSpacerHeight = 0,
  markdownExtractionMode = 'default',
  isLoading = false,
  defaultAgent = 'arxiv' as AgentKind,
  onLoginClick,
  onBringYourOwnKeyClick,
}: {
  messages: ChatMessage[],
  endRef: React.RefObject<HTMLDivElement>,
  bottomSpacerHeight?: number,
  markdownExtractionMode?: 'default' | 'robust',
  isLoading?: boolean,
  defaultAgent?: AgentKind,
  onLoginClick: () => void,
  onBringYourOwnKeyClick: () => void,
}) {
  const extractMarkdownText = useCallback((children: ReactNode): string => {
    return markdownExtractionMode === 'robust'
      ? robustMarkdownText(children)
      : defaultMarkdownText(children)
  }, [markdownExtractionMode])

  const renderParagraph = useCallback((raw: string, props: ComponentPropsWithoutRef<'p'>) => {
    const cleaned = raw
      .replace(/Change topic to:[^\n\r]*/gi, '')
      .replace(/^\s*-\s*Article ID:[^\n\r]*$/gim, '')
      .trim()
    const hash = extractPaperHash(cleaned)
    if (cleaned.includes('Hash:') && hash) {
      return (
        <div>
          <ScrollableThumbnails hash={ hash } paperTitle='Paper Preview' maxThumbnails={ 8 } />
        </div>
      )
    }

    if (!cleaned) return null
    return <p { ...props }>{ cleaned }</p>
  }, [])

  const showLoadingSkeleton = isLoading && messages.length === 0
  const showLoadingBanner = isLoading && messages.length > 0

  return (
    <div className="px-4 space-y-4">
      {showLoadingBanner && (
        <div className="flex justify-center pt-2">
          <div className="flex items-center gap-2 rounded-full bg-cyan-500/10 px-3 py-1 text-xs text-cyan-100">
            <div className="h-2 w-2 rounded-full bg-cyan-300 animate-ping" />
            <span>Refreshing conversation…</span>
          </div>
        </div>
      )}

      {showLoadingSkeleton
        ? (
          <div className="space-y-6">
            {[
              { role: 'assistant' as const, lineWidths: ['w-28', 'w-64', 'w-52'] },
              { role: 'user' as const, lineWidths: ['w-40', 'w-56'] },
              { role: 'assistant' as const, lineWidths: ['w-24', 'w-48', 'w-40'] },
            ].map((skeleton, index) => {
              const isUserSkeleton = skeleton.role === 'user'
              return (
                <div
                  key={`skeleton-${index}`}
                  className={`flex w-full ${isUserSkeleton ? 'justify-end' : 'justify-start'}`}
                >
                  <div
                    className={`flex w-full max-w-3xl flex-col gap-2 ${isUserSkeleton ? 'items-end text-right' : 'items-start text-left'}`}
                  >
                    {!isUserSkeleton && (
                      <div className="flex items-center gap-2 text-xs text-white/50">
                        <div className="h-3.5 w-3.5 rounded-full bg-white/10" />
                        <div className="h-3 w-24 rounded bg-white/10 animate-pulse" />
                      </div>
                    )}
                    <div
                      className={`inline-flex w-fit max-w-full rounded-2xl px-4 py-3 ${isUserSkeleton ? 'bg-[#303030]' : 'bg-white/5'} animate-pulse`}
                    >
                      <div className="flex flex-col gap-2">
                        {skeleton.lineWidths.map((width, lineIdx) => (
                          <div
                            key={`skeleton-${index}-line-${lineIdx}`}
                            className={`h-3 rounded ${isUserSkeleton ? 'bg-white/20' : 'bg-white/10'} ${width}`}
                          />
                        ))}
                      </div>
                    </div>
                    <div className={`h-3 w-16 rounded ${isUserSkeleton ? 'bg-white/15' : 'bg-white/8'} animate-pulse`} />
                  </div>
                </div>
              )
            })}
          </div>
        )
        : messages.map((m, idx) => {
          const isUser = m.role === 'user'
          const messageNumber = idx + 1
          const agentKey = !isUser ? (m.agent ?? defaultAgent) : undefined
          const agentMeta = !isUser && agentKey ? agentDisplayMeta[agentKey] : null
          const isLoginPrompt = m.kind === 'loginPrompt'

          if (isLoginPrompt) {
            return (
              <div
                id={ `msg-${messageNumber}` }
                key={ m.id }
                className="flex w-full justify-start"
              >
                <div className="flex w-full max-w-3xl flex-col items-start gap-3 text-left">
                  <div className="w-full max-w-md rounded-xl bg-white/5 p-4 text-sm text-white">
                    <div className="space-y-3">
                      <p className="text-sm text-white/90">
                        { m.content || 'Please register/login or bring your own key to continue.' }
                      </p>
                      <div className="flex flex-col gap-2 sm:flex-row">
                        <Button
                          type="button"
                          size="sm"
                          className="bg-white/20 text-white hover:bg-white/30"
                          onClick={ onLoginClick }
                        >
                          Register / Login
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          className="border border-white/30 bg-transparent text-white hover:border-white/50 hover:bg-white/10"
                          onClick={ onBringYourOwnKeyClick }
                        >
                          Bring your own key
                        </Button>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            )
          }

          const content =
            m.role === 'assistant'
              ? m.content === 'Processing...'
                ? (
                    <div className="flex items-center gap-2">
                      <div className="flex space-x-1">
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" />
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.1s' } } />
                        <div className="w-2 h-2 bg-cyan-400 rounded-full animate-bounce" style={ { animationDelay: '0.2s' } } />
                      </div>
                      <span className="text-sm text-white">Processing...</span>
                    </div>
                  )
                : (
                    <div className="prose prose-sm max-w-none text-white prose-headings:text-white prose-p:text-white prose-strong:text-white prose-code:text-white prose-code:bg-cyan-900/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-cyan-900/30 prose-pre:text-white prose-pre:border prose-pre:border-cyan-400/20 prose-blockquote:text-white prose-blockquote:border-l-cyan-400/50 prose-a:text-[#BDE6F0] prose-a:no-underline hover:prose-a:underline prose-ul:text-white prose-ol:text-white prose-li:text-white prose-ul:marker:text-[#BDE6F0] prose-ol:marker:text-[#BDE6F0]">
                      <ReactMarkdown
                        components={{
                          a: ({ href, children, className, ...props }) => (
                            <a
                              href={ href }
                              target="_blank"
                              rel="noopener noreferrer"
                              className={`${className ? className + ' ' : ''}text-[#BDE6F0] hover:underline`}
                              { ...props }
                            >
                              { children }
                            </a>
                          ),
                          p: ({ children, ...props }) => {
                            const raw = extractMarkdownText(children)
                            return renderParagraph(raw, props)
                          },
                          li: ({ children, ...props }) => {
                            const text = extractMarkdownText(children)
                            const hash = extractPaperHash(text)
                            if (text.includes('Hash:') && hash) {
                              return (
                                <ScrollableThumbnails hash={ hash } paperTitle='Paper Preview' maxThumbnails={ 8 } />
                              )
                            }
                            return <li { ...props }>{ children }</li>
                          },
                        }}
                      >
                        { m.content }
                      </ReactMarkdown>
                    </div>
                  )
              : <div className="whitespace-pre-wrap">{ m.content }</div>

          const alignmentClass = isUser ? 'self-end text-right' : 'self-start text-left'

          return (
            <div
              id={ `msg-${messageNumber}` }
              key={ m.id }
              className={ `flex w-full ${isUser ? 'justify-end' : 'justify-start'}` }
            >
              <div className={ `flex w-full max-w-3xl flex-col gap-2 ${isUser ? 'items-end text-right' : 'items-start text-left'}` }>
                {!isUser && agentMeta && (
                  <div className="flex items-center gap-1.5 text-xs font-semibold tracking-wide text-white">
                    <agentMeta.Icon className="h-3.5 w-3.5 text-white" />
                    <span>{agentMeta.label}</span>
                  </div>
                )}
                {isUser
                  ? (
                    <div className="flex w-full justify-end">
                      <div className="inline-flex w-fit max-w-full text-left sm:max-w-[70%] rounded-2xl bg-[#303030] px-4 py-3 text-sm text-white">
                        { content }
                      </div>
                    </div>
                  )
                  : (
                    <div className="w-full max-w-full text-sm leading-relaxed text-white">
                      { content }
                    </div>
                  )}
                <div
                  className={`mt-1 text-xs cursor-pointer transition-colors text-white ${alignmentClass}`}
                  onClick={ () => { setMidHashInUrl(String(messageNumber)) } }
                  title="Copy link to this message"
                >
                  { new Date().toLocaleTimeString() }
                </div>
              </div>
            </div>
          )
        })
      }
      <div
        ref={ endRef }
        className="m-0 p-0"
        style={{ height: bottomSpacerHeight }}
      />
    </div>
  )
})

type AgentClientProps = {
  a2aEndpoint?: string
  sessionStorageKey?: string
}

const providerByAgent: Record<AgentKind, LlmProviderId> = {
  arxiv: 'gemini',
  pubmed: 'gemini',
}

const providerAuthHeaderBuilders: Record<string, (token: string) => Record<string, string>> = {
  gemini: token => ({ GEMINI_API_KEY: token }),
  openai: token => ({ Authorization: `Bearer ${token}` }),
}

const buildProviderAuthHeaders = (provider: LlmProviderId | undefined, token: string): Record<string, string> => {
  if (!provider || !token) {
    return {}
  }
  const builder = providerAuthHeaderBuilders[provider]
  if (builder) {
    return builder(token)
  }
  return { Authorization: `Bearer ${token}` }
}

export default observer(function AgentClient({
  sessionStorageKey = 'all-agent-sessions',
}: AgentClientProps) {
  const router = useRouter()
  const searchParams = useSearchParams()
  const markdownExtractionMode = 'robust' // Use robust for both

  const store = useLocalObservable(() => ({
    messages: [] as ChatMessage[],
    input: '',
    loading: false,
    sessionId: null as string | null,
    sessions: [] as SessionItem[],
    historyLoading: true,
    sessionsLoading: true,
    activeAgent: 'arxiv' as AgentKind,
    sessionCache: new Map<string, ChatMessage[]>(),
    sessionFetchState: new Map<string, SessionFetchStatus>(),
  }))
  const [sessionPendingDelete, setSessionPendingDelete] = useState<string | null>(null)
  const [isEditingTitle, setIsEditingTitle] = useState(false)
  const [draftSessionTitle, setDraftSessionTitle] = useState('')
  const [isInputFocused, setIsInputFocused] = useState(false)
  const [keyStore, setKeyStore] = useState<LlmKeyStore>({})
  const [isApiKeyDialogOpen, setIsApiKeyDialogOpen] = useState(false)
  const [apiKeyDraft, setApiKeyDraft] = useState('')
  const [apiKeyError, setApiKeyError] = useState<string | null>(null)
  const [isSigningOut, setIsSigningOut] = useState(false)
  const [isAccountMenuOpen, setIsAccountMenuOpen] = useState(false)

  const titleInputRef = useRef<HTMLInputElement | null>(null)
  const titleInputSizerRef = useRef<HTMLSpanElement | null>(null)
  const lastLoadedSessionRef = useRef<string | null>(null)
  const expectedUrlSessionIdRef = useRef<string | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const isComposingRef = useRef(false)
  const apiKeyProvisionPromiseRef = useRef<Promise<string> | null>(null)
  const apiKeyProvisionProviderRef = useRef<LlmProviderId | null>(null)
  const accountMenuTriggerRef = useRef<HTMLButtonElement | null>(null)

  const persistKeyStore = useCallback((updater: (prev: LlmKeyStore) => LlmKeyStore) => {
    setKeyStore(prev => {
      const next = updater(prev)
      writeLlmKeyStore(next)
      return next
    })
  }, [])

  const setKeyForProvider = useCallback((provider: LlmProviderId, entry: StoredLlmKey | null) => {
    persistKeyStore(prev => {
      const next = { ...prev }
      if (entry) {
        next[provider] = entry
      } else {
        delete next[provider]
      }
      return next
    })
  }, [persistKeyStore])

  const activeProvider = providerByAgent[store.activeAgent]
  const activeKeyEntry = activeProvider ? keyStore[activeProvider] : undefined
  const activeKey = activeKeyEntry?.key?.trim() ?? ''

  const {
    user,
    isAuthenticated,
    isLoading: authLoading,
    login: startLogin,
    logout: performLogout,
  } = useAuth()

  const userDisplayName = useMemo(() => {
    if (!user) return ''
    const { name, email, sub } = user
    if (name && name.trim().length > 0) return name.trim()
    if (email && email.trim().length > 0) return email.trim()
    return sub
  }, [user])

  const userSecondaryText = useMemo(() => {
    if (!user) return ''
    if (user.email && user.email !== userDisplayName) {
      return user.email
    }
    return ''
  }, [user, userDisplayName])

  useEffect(() => {
    const disposer = autorun(() => {
      const sessionId = store.sessionId
      if (!sessionId) return

      const snapshot = store.messages.map(message => ({ ...message }))

      runInAction(() => {
        store.sessionCache.set(sessionId, snapshot)
      })
    })

    return () => {
      disposer()
    }
  }, [store])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const stored = readLlmKeyStore()
    const nextStore: LlmKeyStore = { ...stored }
    try {
      const legacyKey = window.localStorage.getItem('ii-commons-a2a-api-key')
      if (legacyKey && legacyKey.trim()) {
        nextStore.gemini = {
          key: legacyKey.trim(),
          source: 'byok',
          updatedAt: Date.now(),
        }
        window.localStorage.removeItem('ii-commons-a2a-api-key')
        writeLlmKeyStore(nextStore)
      }
    } catch { }

    if (Object.keys(nextStore).length > 0) {
      setKeyStore(nextStore)
    }
  }, [])

  useEffect(() => {
    if (isApiKeyDialogOpen) {
      return
    }
    setApiKeyDraft(activeKey)
  }, [activeKey, isApiKeyDialogOpen])

  const handleSignOut = useCallback(async () => {
    setIsAccountMenuOpen(false)
    setIsSigningOut(true)
    try {
      await performLogout()
    } finally {
      setIsSigningOut(false)
      setIsApiKeyDialogOpen(false)
      setApiKeyDraft('')
      setApiKeyError(null)
      apiKeyProvisionPromiseRef.current = null
      apiKeyProvisionProviderRef.current = null
      persistKeyStore(() => ({}))
      accountMenuTriggerRef.current?.focus()
    }
  }, [performLogout, persistKeyStore])
  // Validate UUID format
  const isValidUuid = (uuid: string): boolean => {
    const uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
    return uuidRegex.test(uuid)
  }

  // Generate UUID helper
  const generateUuid = (): string => {
    const cryptoObj = (globalThis as { crypto?: Crypto }).crypto
    if (cryptoObj?.randomUUID) return cryptoObj.randomUUID()
    if (cryptoObj?.getRandomValues) {
      const bytes = new Uint8Array(16)
      cryptoObj.getRandomValues(bytes)
      bytes[6] = (bytes[6] & 0x0f) | 0x40
      bytes[8] = (bytes[8] & 0x3f) | 0x80
      const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = (Math.random() * 16) | 0
      const v = c === 'x' ? r : (r & 0x3) | 0x8
      return v.toString(16)
    })
  }

  const handleSaveApiKey = useCallback(() => {
    if (!activeProvider) {
      setIsApiKeyDialogOpen(false)
      return
    }
    const nextKey = apiKeyDraft.trim()
    if (nextKey) {
      const entry: StoredLlmKey = {
        key: nextKey,
        source: 'byok',
        updatedAt: Date.now(),
      }
      setKeyForProvider(activeProvider, entry)
    } else {
      setKeyForProvider(activeProvider, null)
    }
    setApiKeyDraft(nextKey)
    setApiKeyError(null)
    setIsApiKeyDialogOpen(false)
  }, [activeProvider, apiKeyDraft, setKeyForProvider])

  const openApiKeyDialog = useCallback(() => {
    setApiKeyDraft(activeKey)
    setIsAccountMenuOpen(false)
    setIsApiKeyDialogOpen(true)
  }, [activeKey])

  const ensureApiKey = useCallback(async () => {
    if (!activeProvider) {
      return ''
    }

    const existing = activeKey
    if (existing) {
      return existing
    }

    if (!isAuthenticated) {
      return ''
    }

    if (
      apiKeyProvisionPromiseRef.current &&
      apiKeyProvisionProviderRef.current === activeProvider
    ) {
      return apiKeyProvisionPromiseRef.current
    }

    const provisionPromise = (async () => {
      try {
        const response = await fetch(clientEndpoints.auth.apiKeys, {
          method: 'POST',
          credentials: 'include',
          headers: {
            accept: 'application/json',
          },
        })

        if (!response.ok) {
          const bodyText = await response.text().catch(() => '')
          throw new Error(bodyText || `Failed to provision API key (${response.status})`)
        }

        const data = await response.json().catch(() => null) as { api_key?: string } | null
        const issued = data?.api_key?.trim() ?? ''

        if (!issued) {
          throw new Error('API key missing in response payload')
        }

        const entry: StoredLlmKey = {
          key: issued,
          source: 'provisioned',
          updatedAt: Date.now(),
        }
        setKeyForProvider(activeProvider, entry)
        setApiKeyDraft(issued)
        setApiKeyError(null)
        return issued
      } catch (error) {
        console.error('Failed to provision API key automatically', error)
        setApiKeyError('Could not automatically provision API key, please provide one manually.')
        setIsApiKeyDialogOpen(true)
        return ''
      } finally {
        if (apiKeyProvisionProviderRef.current === activeProvider) {
          apiKeyProvisionPromiseRef.current = null
          apiKeyProvisionProviderRef.current = null
        }
      }
    })()

    apiKeyProvisionPromiseRef.current = provisionPromise
    apiKeyProvisionProviderRef.current = activeProvider
    return provisionPromise
  }, [activeKey, activeProvider, isAuthenticated, setKeyForProvider])

  useEffect(() => {
    if (isAuthenticated) {
      void ensureApiKey()
    }
  }, [isAuthenticated, ensureApiKey])

  // Session management functions
  const loadSessions = useCallback((): SessionItem[] => {
    try {
      const stored = localStorage.getItem(sessionStorageKey)
      if (!stored) return []
      const sessions = JSON.parse(stored) as SessionItem[]
      return sessions
    } catch {
      return []
    }
  }, [sessionStorageKey])

  const saveSessions = useCallback((sessions: SessionItem[]) => {
    try {
      localStorage.setItem(sessionStorageKey, JSON.stringify(sessions))
    } catch {
      // Ignore storage errors
    }
  }, [sessionStorageKey])

  const sortSessions = useCallback(() => {
    store.sessions.sort((a, b) => b.touched_at - a.touched_at)
  }, [store])

  const addOrUpdateSession = useCallback((sessionId: string, name?: string, agent?: AgentKind) => {
    const now = Date.now()
    const existingIndex = store.sessions.findIndex(s => s.id === sessionId)

    let sessionsModified = false

    runInAction(() => {
      if (existingIndex >= 0) {
        // Update existing session's timestamp and name if provided
        const session = store.sessions[existingIndex]
        session.touched_at = now
        if (name && session.name !== name) {
          session.name = name
          sessionsModified = true
        }
        if (agent && session.agent !== agent) {
          session.agent = agent
          sessionsModified = true
        }
      } else {
        // Add new session to the top
        const newSession: SessionItem = {
          id: sessionId,
          name: name || '',
          touched_at: now,
          agent: agent ?? store.activeAgent,
        }
        store.sessions.unshift(newSession)
        sessionsModified = true
      }

      // Trim sessions if over the limit
      if (store.sessions.length > 50) {
        const keptSessions = store.sessions.slice(0, 50)
        const removedSessions = store.sessions.slice(50)
        store.sessions = keptSessions
        for (const removed of removedSessions) {
          store.sessionCache.delete(removed.id)
          store.sessionFetchState.delete(removed.id)
        }
        sessionsModified = true
      }
    })

    // Save sessions to localStorage if they were modified
    if (sessionsModified) {
      saveSessions(store.sessions)
    }
  }, [store, saveSessions])

  // Initialize sessions from localStorage
  useEffect(() => {
    const storedSessions = loadSessions()
    runInAction(() => {
      store.sessions = storedSessions
      sortSessions()
      store.sessionsLoading = false
    })
  }, [store, loadSessions, sortSessions])

  // Unified session handling: load session and restore chat history
  const loadSession = useCallback(async (sessionId: string) => {
    if (!isValidUuid(sessionId)) return

    const existingSession = store.sessions.find(s => s.id === sessionId)
    let sessionAgent: AgentKind = existingSession?.agent ?? store.activeAgent

    if (existingSession?.agent && existingSession.agent !== store.activeAgent) {
      runInAction(() => {
        store.activeAgent = existingSession.agent as AgentKind
      })
    }

    const fetchState = store.sessionFetchState.get(sessionId)
    const isFetchInFlight = fetchState === 'loading'
    const shouldFetch = fetchState !== 'loaded'
    const cached = store.sessionCache.get(sessionId)

    lastLoadedSessionRef.current = sessionId
    runInAction(() => {
      store.sessionId = sessionId
      store.historyLoading = shouldFetch
      store.messages = cached ? cached.map(message => ({ ...message })) : []
    })
    addOrUpdateSession(sessionId, existingSession?.name, sessionAgent)

    const resolvedSession = store.sessions.find(s => s.id === sessionId)
    const resolvedTopic = resolvedSession?.name?.trim()
    if (!shouldFetch) {
      setTopicHashInUrl(resolvedTopic || undefined)
    }

    if (!shouldFetch || isFetchInFlight) {
      return
    }

    runInAction(() => {
      store.sessionFetchState.set(sessionId, 'loading')
    })

    let nextFetchState: SessionFetchStatus = 'loaded'

    try {
      const resp = await fetch(`/api/session/${sessionId}`)
      if (!resp.ok) {
        nextFetchState = 'idle'
      } else {
        const data = (await resp.json()) as {
          session?: (Record<string, unknown> & { session_id?: string; topic?: string })
          history?: Array<{ user_message?: string; agent_message?: string }>
        }
        const history = Array.isArray(data.history) ? data.history : []
        const resolvedAgent = extractAgentKindFromSessionPayload(data.session) ?? sessionAgent

        if (resolvedAgent !== sessionAgent) {
          sessionAgent = resolvedAgent
          runInAction(() => {
            store.activeAgent = resolvedAgent
          })
        }

        const restored: ChatMessage[] = []
        for (const h of history) {
          const u = (h.user_message || '').trim()
          const a = (h.agent_message || '').trim()
          if (u) restored.push({ id: createId(), role: 'user', content: u })
          if (a) restored.push({ id: createId(), role: 'assistant', content: a, agent: sessionAgent })
        }

        const topicFromResponse = typeof data.session?.topic === 'string' && data.session.topic
          ? data.session.topic
          : undefined
        if (topicFromResponse || sessionAgent !== existingSession?.agent) {
          addOrUpdateSession(sessionId, topicFromResponse, sessionAgent)
        }

        runInAction(() => {
          if (store.historyLoading) {
            store.messages = restored
            if (topicFromResponse) {
              setTopicHashInUrl(topicFromResponse)
            }
          }
        })
      }
    } catch {
      nextFetchState = 'idle'
    } finally {
      runInAction(() => {
        store.historyLoading = false
        store.sessionFetchState.set(sessionId, nextFetchState)
      })
    }
  }, [store, addOrUpdateSession])

  const selectSession = (sessionId: string) => {
    const sessionRecord = store.sessions.find(s => s.id === sessionId)
    if (sessionRecord?.agent && sessionRecord.agent !== store.activeAgent) {
      runInAction(() => {
        store.activeAgent = sessionRecord.agent as AgentKind
      })
    }
    loadSession(sessionId)

    // Clear input and loading state
    runInAction(() => {
      store.input = ''
      store.loading = false
    })

    const url = new URL(window.location.href)
    url.searchParams.set('sid', sessionId)
    expectedUrlSessionIdRef.current = sessionId
    router.replace(url.pathname + url.search, { scroll: false })
  }

  const deleteSession = useCallback((sessionId: string) => {
    let updatedSessions: SessionItem[] = []

    // Remove from sessions list
    runInAction(() => {
      store.sessions = store.sessions.filter(s => s.id !== sessionId)
      updatedSessions = store.sessions.slice()
    })
    saveSessions(updatedSessions)

    runInAction(() => {
      store.sessionCache.delete(sessionId)
      store.sessionFetchState.delete(sessionId)
    })

    // If this was the current session, select the most recently used one or create new
    if (store.sessionId === sessionId) {
      const remainingSessions = [...updatedSessions].sort((a, b) => b.touched_at - a.touched_at)
      const mostRecentSession = remainingSessions.length > 0 ? remainingSessions[0] : null

      if (mostRecentSession) {
        loadSession(mostRecentSession.id)

        runInAction(() => {
          store.input = ''
          store.loading = false
        })

        const url = new URL(window.location.href)
        url.searchParams.set('sid', mostRecentSession.id)
        expectedUrlSessionIdRef.current = mostRecentSession.id
        router.replace(url.pathname + url.search, { scroll: false })
      } else {
        const newSessionId = generateUuid()
        loadSession(newSessionId)

        runInAction(() => {
          store.input = ''
          store.loading = false
        })

        const url = new URL(window.location.href)
        url.searchParams.set('sid', newSessionId)
        expectedUrlSessionIdRef.current = newSessionId
        router.replace(url.pathname + url.search, { scroll: false })
        setTopicHashInUrl('')
      }
    }
  }, [store, router, loadSession, saveSessions])

  // Initialize session ID from URL or generate new one
  useEffect(() => {
    const urlSessionId = searchParams.get('sid')

    if (expectedUrlSessionIdRef.current && urlSessionId !== expectedUrlSessionIdRef.current) {
      return
    }

    if (expectedUrlSessionIdRef.current && urlSessionId === expectedUrlSessionIdRef.current) {
      expectedUrlSessionIdRef.current = null
    }

    if (urlSessionId && isValidUuid(urlSessionId)) {
      if (lastLoadedSessionRef.current !== urlSessionId) {
        lastLoadedSessionRef.current = urlSessionId
        loadSession(urlSessionId)
      }
      return
    }

    if (!store.sessionId && !lastLoadedSessionRef.current) {
      const newSessionId = generateUuid()
      lastLoadedSessionRef.current = newSessionId
      loadSession(newSessionId)
      const url = new URL(window.location.href)
      url.searchParams.set('sid', newSessionId)
      expectedUrlSessionIdRef.current = newSessionId
      router.replace(url.pathname + url.search, { scroll: false })
    }
  }, [searchParams, store.sessionId, router, loadSession])

  // Update URL when session ID changes
  useEffect(() => {
    if (store.sessionId) {
      const url = new URL(window.location.href)
      const currentSid = url.searchParams.get('sid')
      if (currentSid !== store.sessionId) {
        url.searchParams.set('sid', store.sessionId)
        expectedUrlSessionIdRef.current = store.sessionId
        router.replace(url.pathname + url.search, { scroll: false })
      }
    }
  }, [store.sessionId, router])

  const endRef = useRef<HTMLDivElement | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  const inputContainerRef = useRef<HTMLDivElement | null>(null)
  const DEFAULT_BOTTOM_GAP = 160
  const bottomGapRef = useRef<number>(DEFAULT_BOTTOM_GAP)
  const [bottomSpacerHeight, setBottomSpacerHeight] = useState<number>(DEFAULT_BOTTOM_GAP)
  const midScrollAttemptRef = useRef<number>(0)
  const midScrolledRef = useRef<boolean>(false)
  const midRetryTimeoutRef = useRef<number | null>(null)
  const midEarlyAttemptTimeoutRef = useRef<number | null>(null)
  const pendingAssistantAutoScrollRef = useRef<boolean>(false)
  const stickToBottomRef = useRef<boolean>(true)

  // Hard-align to bottom across a few frames so streaming updates stay visible
  const scrollToBottom = useCallback(() => {
    const container = scrollContainerRef.current
    const endAnchor = endRef.current
    if (!container && !endAnchor) return

    const hardAlign = () => {
      if (container) {
        const maxScrollTop = Math.max(container.scrollHeight - container.clientHeight, 0)
        const target = maxScrollTop
        container.scrollTop = target
        container.scrollTo?.({ top: target, behavior: 'auto' })
      }
      if (endAnchor) {
        try {
          endAnchor.scrollIntoView({ block: 'nearest', behavior: 'auto' })
        } catch {
          endAnchor.scrollIntoView()
        }
      }
    }

    const scheduleAlign = (delay: number) => {
      if (delay === 0) {
        requestAnimationFrame(hardAlign)
      } else {
        window.setTimeout(() => {
          requestAnimationFrame(hardAlign)
        }, delay)
      }
    }

    scheduleAlign(0)
    scheduleAlign(120)
    scheduleAlign(320)
    stickToBottomRef.current = true
  }, [])

  const refreshBottomGap = useCallback(() => {
    const container = scrollContainerRef.current
    const input = inputContainerRef.current
    if (typeof window === 'undefined') {
      bottomGapRef.current = DEFAULT_BOTTOM_GAP
      setBottomSpacerHeight(DEFAULT_BOTTOM_GAP)
      return
    }

    let paddingBottom = 0
    if (container) {
      try {
        const styles = window.getComputedStyle(container)
        paddingBottom = Number.parseFloat(styles.paddingBottom) || 0
      } catch { }
    }

    const inputHeight = input?.offsetHeight ?? 0
    const calculatedGap = inputHeight + paddingBottom + 24
    const nextGap = Math.max(calculatedGap, DEFAULT_BOTTOM_GAP)

    bottomGapRef.current = nextGap
    setBottomSpacerHeight(prev => (Math.abs(prev - nextGap) > 1 ? nextGap : prev))
  }, [DEFAULT_BOTTOM_GAP])

  // Try to scroll to #mid target, with retries until element exists
  const attemptScrollToMid = useCallback((): boolean => {
    try {
      const mid = getMidFromUrl()
      if (!mid) return false
      const el = document.getElementById(`msg-${mid}`)
      if (el) {
        el.scrollIntoView({ block: 'start', behavior: 'auto' })
        midScrolledRef.current = true

        return true
      }
      if (midScrollAttemptRef.current < 20) { // retry up to ~1s (20 * 50ms)
        midScrollAttemptRef.current += 1

        if (midRetryTimeoutRef.current) {
          clearTimeout(midRetryTimeoutRef.current)
        }
        midRetryTimeoutRef.current = window.setTimeout(() => {
          attemptScrollToMid()
        }, 50)
      }
    } catch { }
    return false
  }, [])

  // Listen for mid-scroll requests (e.g., when hash changes after initial render)
  useEffect(() => {
    const handler = () => {
      if (!midScrolledRef.current) {
        attemptScrollToMid()
      }
    }
    window.addEventListener('mid-scroll-request', handler)
    return () => window.removeEventListener('mid-scroll-request', handler)
  }, [attemptScrollToMid])

  // Cleanup any pending mid-related timeouts on unmount
  useEffect(() => {
    return () => {
      if (midRetryTimeoutRef.current) {
        clearTimeout(midRetryTimeoutRef.current)
        midRetryTimeoutRef.current = null
      }
      if (midEarlyAttemptTimeoutRef.current) {
        clearTimeout(midEarlyAttemptTimeoutRef.current)
        midEarlyAttemptTimeoutRef.current = null
      }
    }
  }, [])

  useLayoutEffect(() => {
    if (typeof window === 'undefined') return

    refreshBottomGap()

    const handleResize = () => {
      refreshBottomGap()
    }

    window.addEventListener('resize', handleResize)

    let observer: ResizeObserver | null = null
    try {
      if (typeof ResizeObserver !== 'undefined') {
        const input = inputContainerRef.current
        if (input) {
          observer = new ResizeObserver(() => {
            refreshBottomGap()
          })
          observer.observe(input)
        }
      }
    } catch { }

    return () => {
      window.removeEventListener('resize', handleResize)
      observer?.disconnect()
    }
  }, [refreshBottomGap, store.messages.length])

  // Scroll with delay to ensure DOM is fully updated
  const scrollToBottomWithDelay = useCallback((delay: number = 100) => {
    window.setTimeout(() => {
      requestAnimationFrame(scrollToBottom)
    }, delay)
  }, [scrollToBottom])

  useEffect(() => {
    if (stickToBottomRef.current) {
      scrollToBottomWithDelay(40)
    }
  }, [bottomSpacerHeight, scrollToBottomWithDelay])

  useEffect(() => {
    const container = scrollContainerRef.current
    if (!container) return

    const handleScroll = () => {
      const distanceFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight
      const gap = bottomGapRef.current || DEFAULT_BOTTOM_GAP
      const threshold = Math.max(gap + 48, 200)
      const nearBottom = distanceFromBottom <= threshold
      stickToBottomRef.current = nearBottom
      if (!nearBottom && pendingAssistantAutoScrollRef.current) {
        pendingAssistantAutoScrollRef.current = false
      }
    }

    handleScroll()
    container.addEventListener('scroll', handleScroll)
    return () => {
      container.removeEventListener('scroll', handleScroll)
    }
  }, [])

  const clearMidAnchor = useCallback(() => {
    midScrolledRef.current = false
    try {
      const currentMid = getMidFromUrl()
      if (currentMid) {
        setMidHashInUrl(null)
      }
    } catch { }
  }, [])

  // Auto-scroll when messages change (new message or expanded content)
  useLayoutEffect(() => {
    if (store.messages.length === 0) return

    // Decide behavior based on presence of #mid
    try {
      const mid = getMidFromUrl()
      if (mid) {
        // If URL hash targets a specific message id, scroll to it (with retries) once
        if (!midScrolledRef.current) {
          const didScroll = attemptScrollToMid()
          if (!didScroll) {
            // Wait for retries to handle scrolling; skip bottom scroll for now
            return
          }
        }
        // If already scrolled to mid, do nothing further
        return
      }
    } catch { }

    const totalMessages = store.messages.length
    const lastMessage = store.messages[totalMessages - 1]
    const lastMessageContent = lastMessage?.content

    if (
      lastMessage?.role === 'assistant' &&
      lastMessageContent === 'Processing...' &&
      pendingAssistantAutoScrollRef.current
    ) {
      scrollToBottom()
      return
    }

    if (lastMessage?.role === 'user') {
      scrollToBottom()
      return
    }

    const delay = lastMessage?.role === 'assistant' && lastMessageContent !== 'Processing...'
      ? 200 // longer delay for expanded assistant content
      : 100 // standard delay for new messages

    scrollToBottomWithDelay(delay)
  }, [store.messages.length, store.messages, scrollToBottomWithDelay, attemptScrollToMid, scrollToBottom])

  // On mount, if hash already has mid, kick off an early scroll attempt before messages
  useEffect(() => {
    const mid = getMidFromUrl()
    if (mid) {
      if (midEarlyAttemptTimeoutRef.current) {
        clearTimeout(midEarlyAttemptTimeoutRef.current)
      }
      midEarlyAttemptTimeoutRef.current = window.setTimeout(() => {
        if (!midScrolledRef.current) attemptScrollToMid()
      }, 0)
    }
  }, [attemptScrollToMid])

  // Auto-scroll during streaming updates of assistant message
  const lastMessage = store.messages[store.messages.length - 1]
  const lastMessageContent = lastMessage?.content
  useLayoutEffect(() => {
    if (store.messages.length > 0 && lastMessage?.role === 'assistant') {
      const isProcessingPlaceholder = lastMessageContent === 'Processing...'
      const shouldStick = pendingAssistantAutoScrollRef.current || stickToBottomRef.current
      if (!shouldStick) return

      // If a mid anchor is active, do not auto-scroll on streaming
      try {
        const mid = getMidFromUrl()
        if (mid || midScrolledRef.current) return
      } catch { }

      if (isProcessingPlaceholder) {
        scrollToBottom()
      } else {
        scrollToBottom()
        scrollToBottomWithDelay(80)
      }
    }
  }, [lastMessageContent, lastMessage?.role, store.messages.length, scrollToBottom, scrollToBottomWithDelay])

  const startNewConversation = () => {
    // Generate new session ID and use unified loading logic
    const newSessionId = generateUuid()
    loadSession(newSessionId)

    // Clear input and loading state
    runInAction(() => {
      store.input = ''
      store.loading = false
    })

    // Update URL with new session ID
    const url = new URL(window.location.href)
    url.searchParams.set('sid', newSessionId)
    expectedUrlSessionIdRef.current = newSessionId
    router.replace(url.pathname + url.search, { scroll: false })
  }

  // Handle topic update from assistant messages
  const handleTopicUpdate = useCallback((topic: string) => {
    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, topic, store.activeAgent)
      // Reflect topic in URL hash
      setTopicHashInUrl(topic)
    }
  }, [store.sessionId, store.activeAgent, addOrUpdateSession])

  const send = async (overrideText?: string) => {
    const a2aEndpoint = store.activeAgent === 'arxiv'
      ? clientEndpoints.a2a.root
      : clientEndpoints.api.pubmedA2A
    const rawText = overrideText ?? store.input
    const text = rawText.trim()
    if (!text || store.loading) return

    const userMsg: ChatMessage = { id: createId(), role: 'user', content: text }
    runInAction(() => {
      store.historyLoading = false
      store.messages.push(userMsg)
      store.input = ''
    })
    clearMidAnchor()
    scrollToBottom()
    stickToBottomRef.current = true

    if (typeof window !== 'undefined') {
      window.requestAnimationFrame(() => {
        const textarea = textareaRef.current
        if (textarea) {
          textarea.style.height = 'auto'
        }
        refreshBottomGap()
      })
    }

    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, undefined, store.activeAgent)
    }

    const userProvidedKey = activeKey

    if (!isAuthenticated && !userProvidedKey) {
      runInAction(() => {
        store.loading = false
        const previousMessage = store.messages[store.messages.length - 2]
        if (previousMessage?.kind !== 'loginPrompt') {
          store.messages.push({
            id: createId(),
            role: 'assistant',
            content: 'Please register/login or bring your own key to continue.',
            kind: 'loginPrompt',
          })
        }
      })
      clearMidAnchor()
      scrollToBottomWithDelay()
      return
    }

    const authToken = userProvidedKey || await ensureApiKey()
    if (!authToken) {
      runInAction(() => {
        store.loading = false
      })
      return
    }

    runInAction(() => {
      store.loading = true
    })

    // Create assistant message placeholder for streaming
    const assistantMsg: ChatMessage = {
      id: createId(),
      role: 'assistant',
      content: 'Processing...',
      agent: store.activeAgent,
    }
    const assistantMsgId = assistantMsg.id
    let assistantIndex = -1
    runInAction(() => {
      store.messages.push(assistantMsg)
      assistantIndex = store.messages.length - 1
    })
    pendingAssistantAutoScrollRef.current = true
    clearMidAnchor()
    scrollToBottom()
    stickToBottomRef.current = true

    const updateAssistantContent = (incoming: string, isFinal: boolean) => {
      if (!incoming) return

      let finalContent = ''

      runInAction(() => {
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

      const shouldAutoScroll = pendingAssistantAutoScrollRef.current || stickToBottomRef.current
      if (shouldAutoScroll) {
        scrollToBottom()
        scrollToBottomWithDelay(80)
      }

      pendingAssistantAutoScrollRef.current = shouldAutoScroll && !isFinal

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
      // Build full JSON-RPC body per A2A spec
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

      // Call a2a endpoint via our API route (transparent proxy)
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream, application/json',
        ...buildProviderAuthHeaders(activeProvider, authToken),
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

                  applyParsedStreamingPayload(parsed)
                } catch (error) {
                  console.warn('Failed to parse SSE data:', data, 'Error:', error)
                  // If it's not valid JSON, treat as plain text
                  if (data && typeof data === 'string') {
                    updateAssistantContent(data, false)
                  }
                }
              } else if (trimmedLine.startsWith('{')) {
                // JSON Lines format
                try {
                  const parsed = JSON.parse(trimmedLine)
                  applyParsedStreamingPayload(parsed)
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
      pendingAssistantAutoScrollRef.current = false
      runInAction(() => {
        store.loading = false
      })
    }
  }

  const activeSession = store.sessions.find((session) => session.id === store.sessionId)
  const activeSessionTitle =
    activeSession?.name?.trim() || (store.sessionId ? `Chat ${store.sessionId.slice(0, 4)}` : 'New conversation')
  const messageStatusLabel =
    store.messages.length > 0
      ? `${store.messages.length} ${store.messages.length === 1 ? 'message' : 'messages'}`
      : 'Ready when you are'
  const activeSessionAgent: AgentKind = store.sessionId
    ? (store.sessions.find((session) => session.id === store.sessionId)?.agent ?? store.activeAgent)
    : store.activeAgent

  useEffect(() => {
    if (!isEditingTitle) {
      setDraftSessionTitle(activeSessionTitle)
    }
  }, [activeSessionTitle, isEditingTitle])

  useEffect(() => {
    if (isEditingTitle && titleInputRef.current) {
      titleInputRef.current.focus()
      titleInputRef.current.select()
    }
  }, [isEditingTitle])

  useLayoutEffect(() => {
    if (typeof window === 'undefined') return
    const input = titleInputRef.current
    if (!input) return

    if (!isEditingTitle) {
      input.style.width = ''
      return
    }

    const sizer = titleInputSizerRef.current
    if (!sizer) return

    const computedStyle = window.getComputedStyle(input)
    const paddingLeft = Number.parseFloat(computedStyle.paddingLeft) || 0
    const paddingRight = Number.parseFloat(computedStyle.paddingRight) || 0
    const minWidthFromStyle = Number.parseFloat(computedStyle.minWidth) || 0
    const measuredWidth = sizer.offsetWidth + paddingLeft + paddingRight + 4
    const width = Math.max(120, minWidthFromStyle, Math.ceil(measuredWidth))
    input.style.width = `${width}px`
  }, [draftSessionTitle, isEditingTitle])

  const commitSessionTitle = useCallback(() => {
    const trimmed = draftSessionTitle.trim()
    if (!store.sessionId) {
      setIsEditingTitle(false)
      return
    }

    if (trimmed && trimmed !== activeSession?.name?.trim()) {
      handleTopicUpdate(trimmed)
    }

    const nextTitle = trimmed || activeSessionTitle
    setDraftSessionTitle(nextTitle)
    setIsEditingTitle(false)
  }, [activeSession?.name, activeSessionTitle, draftSessionTitle, handleTopicUpdate, store.sessionId])

  const cancelSessionTitleEdit = useCallback(() => {
    setIsEditingTitle(false)
    setDraftSessionTitle(activeSessionTitle)
  }, [activeSessionTitle])

  const sessionTitlePlaceholder = 'Rename conversation'

  const placeholderText =
    store.activeAgent === 'pubmed'
      ? 'Ask me anything about PubMed literature...'
      : 'Ask me anything about arXiv papers...'

  const isInitialLoading = store.historyLoading && store.messages.length === 0
  const showWelcomeScreen = !store.historyLoading && store.messages.length === 0
  const activePresetQuestions = PRESET_QUESTIONS[store.activeAgent].slice(0, 3)
  const showPresetQuestions = showWelcomeScreen && store.input.trim().length === 0

  useEffect(() => {
    if (!showWelcomeScreen) return
    const textarea = textareaRef.current
    if (!textarea) return
    const frame = requestAnimationFrame(() => {
      textarea.focus()
      setIsInputFocused(true)
    })
    return () => cancelAnimationFrame(frame)
  }, [showWelcomeScreen])

  const handlePresetQuestionSelect = (question: string) => {
    if (store.loading) return
    runInAction(() => {
      store.input = question
    })
    textareaRef.current?.focus()
    void send(question)
  }

  const renderInputArea = (variant: 'welcome' | 'chat') => {
    const outerClass =
      variant === 'chat'
        ? 'sticky bottom-0 z-20 bg-[#171E1C]/95 pb-4 px-4 backdrop-blur'
        : 'w-full mt-8'

    const widthClass =
      variant === 'chat' ? 'mx-auto w-full max-w-4xl' : 'w-full max-w-3xl'

    const borderClass = isInputFocused
      ? 'border-[hsl(var(--custom-border-color))]'
      : 'border-white/10'

    const trimmedInput = store.input.trim()
    const shouldShowPresets = variant === 'welcome' && showPresetQuestions

    return (
      <div
        className={outerClass}
        ref={variant === 'chat' ? inputContainerRef : undefined}
      >
        <div className={widthClass}>
          <div
            className={`relative w-full rounded-xl border ${borderClass} bg-[#101917]/60 shadow-lg shadow-black/10`}
          >
            <textarea
              ref={textareaRef}
              value={store.input}
              onChange={(e) => {
                runInAction(() => {
                  store.input = e.target.value
                })
              }}
              placeholder={placeholderText}
              className="w-full resize-none bg-transparent p-4 pb-12 text-sm text-cyan-100 placeholder:text-cyan-300/50 focus:outline-none focus:ring-0"
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  const nativeEvent = e.nativeEvent
                  if (
                    nativeEvent.isComposing ||
                    nativeEvent.keyCode === 229 ||
                    isComposingRef.current
                  ) {
                    return
                  }

                  e.preventDefault()
                  void send()
                }
              }}
              onCompositionStart={() => {
                isComposingRef.current = true
              }}
              onCompositionEnd={() => {
                isComposingRef.current = false
              }}
              onInput={(e) => {
                const target = e.target as HTMLTextAreaElement
                target.style.height = 'auto'
                target.style.height = Math.min(target.scrollHeight, 200) + 'px'
                refreshBottomGap()
              }}
              onFocus={() => {
                setIsInputFocused(true)
              }}
              onBlur={(event) => {
                const related = event.relatedTarget as HTMLElement | null
                if (related && event.currentTarget.contains(related)) {
                  return
                }
                setIsInputFocused(false)
              }}
            />
            <div className="absolute bottom-2 left-2">
              <Tabs
                value={store.activeAgent}
                onValueChange={(value) => {
                  store.activeAgent = value as AgentKind
                  requestAnimationFrame(() => {
                    textareaRef.current?.focus()
                  })
                }}
              >
                <TabsList>
                  <TabsTrigger
                    value="arxiv"
                  >
                    <FileText className="mr-2 h-4 w-4" />
                    arXiv
                  </TabsTrigger>
                  <TabsTrigger
                    value="pubmed"
                  >
                    <HeartPulse className="mr-2 h-4 w-4" />
                    PubMed
                  </TabsTrigger>
                </TabsList>
              </Tabs>
            </div>
            <Button
              onClick={() => { void send() }}
              disabled={store.loading || trimmedInput.length === 0}
              className="absolute bottom-4 right-4 flex h-10 w-10 items-center justify-center rounded-full bg-[hsl(var(--custom-border-color))] text-black hover:bg-[hsl(var(--custom-border-color))]"
              aria-label="Send message"
            >
              <svg className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 12l7-7m0 0l7 7m-7-7v14" />
              </svg>
            </Button>
          </div>
          {variant === 'welcome' ? (
            <div
              className={`mt-4 space-y-2 transition-opacity duration-200 ${shouldShowPresets ? 'visible opacity-100' : 'invisible opacity-0 pointer-events-none'}`}
              aria-hidden={!shouldShowPresets}
            >
              {activePresetQuestions.map((question, index) => (
                <button
                  key={`${store.activeAgent}-${index}`}
                  type="button"
                  onMouseDown={(event) => {
                    event.preventDefault()
                  }}
                  onClick={() => handlePresetQuestionSelect(question)}
                  className="flex w-full items-center gap-3 rounded-lg border border-white/10 bg-[#101917]/80 px-4 py-3 text-left text-sm text-cyan-100 transition hover:border-white/30 hover:bg-[#132321]"
                >
                  <HelpCircle className="h-4 w-4 text-cyan-300" />
                  <span className="flex-1">{question}</span>
                </button>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    )
  }

  return (
    <>
      <Sidebar className="border-r border-white/10 bg-[#101917] text-cyan-50">
        <SidebarHeader className="">
          <div className="flex items-center gap-3 rounded-lg px-2 py-2">
            <Image src="/Sky-Logo-icon-only.webp" alt="II-Agent Logo" width={32} height={32} />
            <div className="flex flex-col">
              <span className="text-sm font-semibold tracking-tight text-white">II-Commons</span>
              <span className="text-xs text-white/70">AI-driven paper analysis</span>
            </div>
          </div>
          <Button
            onClick={startNewConversation}
            className="w-full justify-center gap-2 bg-[#BDE6F0] text-black hover:bg-[#a6dcea]"
          >
            <Edit className="h-4 w-4" />
            New Chat
          </Button>
        </SidebarHeader>
        <SidebarContent className="scrollbar-custom">
          <SidebarGroup>
            <SidebarGroupLabel>Recent conversations</SidebarGroupLabel>
            <SidebarGroupContent>
              {store.sessionsLoading ? (
                <div className="space-y-2.5">
                  {[0, 1, 2].map(index => (
                    <Skeleton
                      key={`session-skeleton-${index}`}
                      className="h-9 w-full rounded-lg bg-white/10"
                    />
                  ))}
                </div>
              ) : store.sessions.length > 0 ? (
                <SidebarMenu>
                  {store.sessions.map((session) => {
                    const sessionLabel = session.name || `Chat ${session.id.slice(0, 4)}`
                    return (
                      <SidebarMenuItem key={session.id}>
                        <SidebarMenuButton
                          asChild
                          isActive={store.sessionId === session.id}
                          tooltip={sessionLabel}
                          className="text-white hover:text-white data-[active=true]:text-cyan-100 data-[active=true]:hover:text-cyan-100"
                        >
                          <button
                            type="button"
                            onClick={() => selectSession(session.id)}
                            className="flex w-full items-center gap-2"
                            title={sessionLabel}
                          >
                            <span className="flex-1 truncate" title={sessionLabel}>{sessionLabel}</span>
                          </button>
                        </SidebarMenuButton>
                        <Popover
                          open={sessionPendingDelete === session.id}
                          onOpenChange={(open) => {
                            setSessionPendingDelete(open ? session.id : null)
                          }}
                        >
                          <PopoverTrigger asChild>
                            <SidebarMenuAction
                              asChild
                              showOnHover
                              className="text-red-400 hover:text-red-300"
                            >
                              <button
                                type="button"
                                onClick={(event) => event.stopPropagation()}
                                aria-label={`Delete ${sessionLabel}`}
                              >
                                <Trash2 className="h-4 w-4 hover:text-red-300" />
                              </button>
                            </SidebarMenuAction>
                          </PopoverTrigger>
                          <PopoverContent
                            side="right"
                            align="center"
                            sideOffset={12}
                            className="w-60 space-y-3 border border-white/10 bg-[#171E1C] p-3 text-cyan-100 shadow-xl"
                          >
                            <div className="space-y-1">
                              <p className="text-sm font-semibold text-white">Delete this conversation?</p>
                              <p className="text-xs text-white">
                                This will remove {sessionLabel} from your history. This action cannot be undone.
                              </p>
                            </div>
                            <div className="flex justify-end gap-2">
                              <Button
                                variant="ghost"
                                size="sm"
                                className="border border-transparent text-cyan-100 hover:border-white/40 hover:bg-transparent"
                                onClick={(event) => {
                                  event.stopPropagation()
                                  setSessionPendingDelete(null)
                                }}
                              >
                                Cancel
                              </Button>
                              <Button
                                variant="destructive"
                                size="sm"
                                onClick={(event) => {
                                  event.stopPropagation()
                                  deleteSession(session.id)
                                  setSessionPendingDelete(null)
                                }}
                              >
                                Delete
                              </Button>
                            </div>
                          </PopoverContent>
                        </Popover>
                      </SidebarMenuItem>
                    )
                  })}
                </SidebarMenu>
              ) : (
                <div className="rounded-md bg-sidebar-accent/10 px-3 py-4 text-xs text-sidebar-foreground/70">
                  Start a conversation to see it listed here.
                </div>
              )}
            </SidebarGroupContent>
          </SidebarGroup>
          <SidebarGroup className="mt-auto">
            <SidebarGroupLabel>Access</SidebarGroupLabel>
            <SidebarGroupContent>
              <SidebarMenu>
                <SidebarMenuItem>
                  <SidebarMenuButton asChild>
                    <button
                      type="button"
                      className="flex w-full items-center gap-2"
                      onClick={ openApiKeyDialog }
                    >
                      <KeyRound className="h-4 w-4 text-white" />
                      <span className="flex-1 truncate text-white">Bring your own key</span>
                    </button>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        </SidebarContent>
        <SidebarFooter className={`px-3 pb-4 ${isAuthenticated ? 'border-t border-white/10 p-2' : ''}`}>
          <Dialog
            open={ isApiKeyDialogOpen }
            onOpenChange={ (open) => {
              setIsApiKeyDialogOpen(open)
              if (open) {
                setIsAccountMenuOpen(false)
                setApiKeyDraft(activeKey)
              } else {
                accountMenuTriggerRef.current?.focus()
              }
            } }
          >
            <DialogContent className="border border-white/10 bg-[#101917]">
              <DialogHeader>
                <DialogTitle>Bring your own key</DialogTitle>
                <DialogDescription>
                  Please paste your Gemini API key here. We will store it only in this browser and ensure it is not shared with anyone.
                </DialogDescription>
              </DialogHeader>
              <div className="space-y-2">
                <label
                  className="text-xs font-semibold uppercase tracking-wide"
                  htmlFor="api-key-input"
                >
                  Gemini API key
                </label>
                <Input
                  id="api-key-input"
                  type="password"
                  value={ apiKeyDraft }
                  onChange={ (event) => setApiKeyDraft(event.target.value) }
                  placeholder="Paste your API key"
                  className="border-white/30 bg-[#171E1C] focus-visible:ring-cyan-400"
                />
              </div>
              <DialogFooter>
                <DialogClose asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    className="border border-transparent text-cyan-100 hover:border-white/30 hover:bg-transparent hover:text-cyan-50"
                  >
                    Cancel
                  </Button>
                </DialogClose>
                <Button
                  type="button"
                  onClick={ handleSaveApiKey }
                  className="bg-[#BDE6F0] text-black hover:bg-[#a6dcea]"
                >
                  Save
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
          {apiKeyError ? (
            <p className="mb-2 text-xs text-red-300">
              {apiKeyError}
            </p>
          ) : null}
          {authLoading ? (
            <Skeleton className="h-12 w-full bg-white/10" />
          ) : isAuthenticated ? (
            <DropdownMenu open={ isAccountMenuOpen } onOpenChange={ setIsAccountMenuOpen }>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  className="group flex h-12 w-full items-center justify-between gap-3 rounded-lg px-3 text-left text-sm font-medium text-cyan-100 transition-colors hover:bg-white/10 hover:text-white"
                  ref={ accountMenuTriggerRef }
                >
                  <span className="flex flex-col text-left">
                    <span className="text-sm font-semibold text-white">{userDisplayName}</span>
                    {userSecondaryText ? (
                      <span className="text-xs text-cyan-200/70">{userSecondaryText}</span>
                    ) : null}
                  </span>
                  <Ellipsis
                    className="h-4 w-4 text-cyan-200/40 opacity-0 transition-all duration-150 group-hover:opacity-100 group-hover:text-white group-focus-visible:opacity-100 group-focus-visible:text-white"
                    aria-hidden="true"
                  />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent side="right" align="end" className="w-56 border border-white/10 bg-[#101917] text-cyan-100">
                <DropdownMenuItem
                  onSelect={(event) => {
                    event.preventDefault()
                    setIsAccountMenuOpen(false)
                    void handleSignOut()
                  }}
                  disabled={isSigningOut}
                  className="flex cursor-pointer items-center gap-2 text-sm text-white hover:bg-white/10 hover:text-white focus:bg-white/10 focus:text-white disabled:cursor-not-allowed disabled:text-white/60"
                >
                  <LogOut className="h-4 w-4 text-white" />
                  {isSigningOut ? 'Signing out…' : 'Sign out'}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <Button
              className="h-12 w-full justify-center bg-white/10 hover:bg-white/20"
              onClick={() => {
                startLogin()
              }}
            >
              Register / Log in
            </Button>
          )}
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className="bg-[#171E1C] text-cyan-100 min-h-screen">
        {isInitialLoading ? (
          <div className="flex flex-1 min-h-0 flex-col">
            <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-white/10 bg-[#171E1C]/95 px-4 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-white/10 text-cyan-100 hover:bg-white/10" />
              <div className="flex min-w-0 flex-1 items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <Skeleton className="h-4 w-32 bg-white/10" />
                  <Skeleton className="h-3 w-20 bg-white/10" />
                </div>
                <Skeleton className="h-8 w-24 bg-white/10" />
              </div>
            </div>
            <div className="flex flex-1 min-h-0 flex-col">
              <div className="flex-1 overflow-hidden px-4 py-6">
                <div className="mx-auto w-full max-w-4xl space-y-6">
                  {[0, 1, 2].map((index) => {
                    const isUserPlaceholder = index % 2 === 1
                    const bubbleWidths = isUserPlaceholder ? ['w-40', 'w-52'] : ['w-32', 'w-60', 'w-48']
                    return (
                      <div
                        key={`loading-msg-${index}`}
                        className={`flex w-full ${isUserPlaceholder ? 'justify-end' : 'justify-start'}`}
                      >
                        <div
                          className={`flex w-full max-w-3xl flex-col gap-2 ${isUserPlaceholder ? 'items-end text-right' : 'items-start text-left'}`}
                        >
                          {!isUserPlaceholder && (
                            <div className="flex items-center gap-2 text-xs text-white/50">
                              <Skeleton className="h-4 w-4 rounded-full bg-white/10" />
                              <Skeleton className="h-3 w-24 bg-white/10" />
                            </div>
                          )}
                          <div
                            className={`inline-flex w-fit max-w-full ${isUserPlaceholder ? 'bg-[#303030]' : 'bg-white/5'} rounded-2xl px-4 py-3`}
                          >
                            <div className="flex flex-col gap-2">
                              {bubbleWidths.map((width, lineIdx) => (
                                <Skeleton
                                  key={`loading-msg-${index}-line-${lineIdx}`}
                                  className={`h-3 ${isUserPlaceholder ? 'bg-white/20' : 'bg-white/10'} ${width}`}
                                />
                              ))}
                            </div>
                          </div>
                          <Skeleton className="h-3 w-16 bg-white/10" />
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
              <div className="border-t border-white/10 bg-[#171E1C]/95 px-4 pb-4 pt-3">
                <div className="mx-auto w-full max-w-4xl">
                  <div className="rounded-xl border border-white/10 bg-[#101917]/60 p-4">
                    <Skeleton className="h-20 w-full bg-white/10" />
                    <div className="mt-3 flex items-center justify-between">
                      <Skeleton className="h-9 w-24 bg-white/10" />
                      <Skeleton className="h-9 w-16 bg-white/10" />
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        ) : showWelcomeScreen ? (
          <div className="flex flex-1 min-h-0 flex-col">
            <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-white/10 bg-[#171E1C]/95 px-6 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-white/10 text-cyan-100 hover:bg-white/10" />
            </div>
            <div className="flex flex-1 flex-col items-center justify-center px-6 py-16">
              <div className="w-full max-w-3xl space-y-6">
                <div className="space-y-2 text-left">
                  <h1 className="text-4xl font-semibold text-cyan-100 md:text-5xl">Hello,</h1>
                  <p className="text-xl text-cyan-300/80">What can I do for you today?</p>
                </div>
                {renderInputArea('welcome')}
              </div>
            </div>
          </div>
        ) : (
          <>
            <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-white/10 bg-[#171E1C]/95 px-4 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-white/10 text-cyan-100 hover:bg-white/10" />
              <div className="flex min-w-0 flex-col">
                <div className="flex min-w-0 items-center gap-2">
                  {isEditingTitle ? (
                    <div className="relative flex-1 min-w-0">
                      <input
                        ref={titleInputRef}
                        value={draftSessionTitle}
                        onChange={(event) => setDraftSessionTitle(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter') {
                            event.preventDefault()
                            commitSessionTitle()
                          } else if (event.key === 'Escape') {
                            event.preventDefault()
                            cancelSessionTitleEdit()
                          }
                        }}
                        placeholder={sessionTitlePlaceholder}
                        className="w-full border-b border-white/20 bg-transparent text-sm font-semibold text-cyan-100 placeholder:text-cyan-300/50 focus:outline-none focus:ring-0"
                      />
                      <span
                        ref={titleInputSizerRef}
                        aria-hidden
                        className="pointer-events-none whitespace-pre text-sm font-semibold"
                        style={{ position: 'absolute', left: '-9999px', top: '-9999px', visibility: 'hidden' }}
                      >
                        {draftSessionTitle || sessionTitlePlaceholder}
                      </span>
                    </div>
                  ) : (
                    <span className="flex-1 truncate text-sm font-semibold text-cyan-100">
                      {activeSessionTitle}
                    </span>
                  )}
                  {isEditingTitle ? (
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        className="h-7 px-2 text-xs text-cyan-200 border border-transparent hover:border-white/30 hover:text-cyan-50 hover:bg-transparent"
                        onClick={cancelSessionTitleEdit}
                      >
                        Cancel
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        className="h-7 px-2 text-xs bg-white/10 text-cyan-100 hover:bg-white/20"
                        onClick={commitSessionTitle}
                      >
                        Save
                      </Button>
                    </div>
                  ) : null}
                  {/* Temporarily disable conversation title editing.
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label="Edit conversation title"
                    className="h-6 w-6 shrink-0 p-0 text-cyan-200 hover:text-cyan-50 hover:bg-white/10 disabled:opacity-60"
                    onClick={() => {
                      if (isEditingTitle || !store.sessionId) return
                      setDraftSessionTitle(activeSessionTitle)
                      setIsEditingTitle(true)
                    }}
                    disabled={!store.sessionId || isEditingTitle}
                  >
                    <Edit className="h-3.5 w-3.5" />
                  </Button>
                  */}
                </div>
                <span className="text-xs text-cyan-300/70">{messageStatusLabel}</span>
              </div>
            </header>
            <div className="flex flex-1 min-h-0 flex-col">
              <div
                ref={scrollContainerRef}
                className="flex-1 min-h-0 overflow-y-auto px-4 py-6 scrollbar-custom"
              >
                <div className="mx-auto w-full max-w-4xl">
                  <MessageList
                    messages={store.messages}
                    endRef={endRef}
                    bottomSpacerHeight={bottomSpacerHeight}
                    markdownExtractionMode={markdownExtractionMode}
                    isLoading={store.historyLoading}
                    defaultAgent={activeSessionAgent}
                    onLoginClick={startLogin}
                    onBringYourOwnKeyClick={openApiKeyDialog}
                  />
                </div>
              </div>
              {renderInputArea('chat')}
            </div>
          </>
        )}
      </SidebarInset>
    </>
  )
})
