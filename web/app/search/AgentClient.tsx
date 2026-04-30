'use client'

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { observer, useLocalObservable } from 'mobx-react-lite'
import { Edit, MessageSquare } from 'lucide-react'
import { runInAction } from 'mobx'
import { useRouter, useSearchParams } from 'next/navigation'
import { Button } from '@/components/ui/button'
import Image from 'next/image'
import { Sidebar, SidebarContent, SidebarHeader, SidebarFooter, SidebarInset, SidebarRail, SidebarTrigger } from '@/components/ui/sidebar'
import { useAuth } from '@/hooks/useAuth'
import { useTheme } from '@/components/theme/ThemeProvider';
import { LLM_KEYS_STORAGE_KEY, normalizeLlmKeyStore, readLlmKeyStore, writeLlmKeyStore, type LlmProviderId, type LlmKeyStore, type StoredLlmKey } from '@/lib/llmKeyStore'
import { Conversation, ConversationContent, ConversationEmptyState, ConversationScrollButton } from '@/components/ai-elements/conversation'
import type { StickToBottomContext } from 'use-stick-to-bottom'
import { setTopicHashInUrl } from './lib'
import type { AgentKind, ChatMessage, SessionItem, SessionFetchStatus, AgentClientProps } from './types'
import { MessageList } from './components/MessageList'
import ConversationHeader from './components/ConversationHeader'
import SessionsList from './components/SessionsList'
import SearchInputArea from './components/SearchInputArea'
import AccessControls from './components/AccessControls'
import ApiKeyDialog from './components/ApiKeyDialog'
import AccountSection from './components/AccountSection'
import InitialLoading from './components/InitialLoading'
import { useMidAnchorScroll } from './hooks/useMidAnchorScroll'
import { useA2AStream } from './hooks/useA2AStream'
import { useAgentSessions } from './hooks/useAgentSessions'
import { useSessionUrlSync } from './hooks/useSessionUrlSync'
import { useWelcomeInputFocus } from './hooks/useWelcomeInputFocus'
import { useWelcomeState } from './hooks/useWelcomeState'
import { usePresetQuestions } from './hooks/usePresetQuestions'

const ACTIVE_AGENT: AgentKind = 'iic'
const PRESET_QUESTIONS: string[] = [
  'What are the latest arXiv papers on diffusion models?',
  'Show me arXiv research on large language models for science.',
  'Find PubMed studies about Alzheimer\'s disease biomarkers.',
]
const ACTIVE_PROVIDER: LlmProviderId = 'azure_openai'

export default observer(({
  sessionStorageKey = 'all-agent-sessions',
}: AgentClientProps) => {
  const router = useRouter()
  const searchParams = useSearchParams()

  const store = useLocalObservable(() => ({
    messages: [] as ChatMessage[],
    input: '',
    loading: false,
    sessionId: null as string | null,
    sessions: [] as SessionItem[],
    historyLoading: true,
    sessionsLoading: true,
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
  const { themeId } = useTheme()
  const isSageTheme = themeId === 'sage'
  const isII2025Theme = themeId === 'ii-2025'
  const chatBrandName = isSageTheme ? 'SAGE' : 'II-Commons'

  const titleInputRef = useRef<HTMLInputElement | null>(null)
  const titleInputSizerRef = useRef<HTMLSpanElement | null>(null)
  const lastLoadedSessionRef = useRef<string | null>(null)
  const expectedUrlSessionIdRef = useRef<string | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const conversationContextRef = useRef<StickToBottomContext | null>(null)
  const isComposingRef = useRef(false)
  const apiKeyProvisionPromiseRef = useRef<Promise<string> | null>(null)
  const apiKeyProvisionProviderRef = useRef<LlmProviderId | null>(null)
  const accountMenuTriggerRef = useRef<HTMLButtonElement | null>(null)
  const hasProcessedQRef = useRef(false)

  const scrollToBottom = useCallback((options?: Parameters<StickToBottomContext['scrollToBottom']>[0]) => {
    const context = conversationContextRef.current
    if (!context) return
    try {
      const result = context.scrollToBottom(options ?? { animation: 'smooth' })
      if (result instanceof Promise) {
        result.catch(() => { })
      }
    } catch { }
  }, [])

  const persistKeyStore = useCallback((updater: (prev: LlmKeyStore) => LlmKeyStore) => {
    setKeyStore(prev => {
      const candidate = updater(prev)
      const normalized = normalizeLlmKeyStore(candidate)
      writeLlmKeyStore(normalized)
      return normalized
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

  const activeProvider = ACTIVE_PROVIDER
  const activeKeyEntry = keyStore[activeProvider]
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
    if (typeof window === 'undefined') return
    const stored = readLlmKeyStore()
    const nextStore: LlmKeyStore = { ...stored }
    try {
      const legacyKey = window.localStorage.getItem('ii-commons-a2a-api-key')
      if (legacyKey && legacyKey.trim()) {
        nextStore.azure_openai = {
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
  const clearAllKeys = useCallback(() => {
    apiKeyProvisionPromiseRef.current = null
    apiKeyProvisionProviderRef.current = null
    setApiKeyDraft('')
    setApiKeyError(null)
    persistKeyStore(() => ({}))
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.removeItem(LLM_KEYS_STORAGE_KEY)
      } catch { }
    }
  }, [persistKeyStore])
  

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

  const handleClearStoredKeys = useCallback(() => {
    if (typeof window !== 'undefined') {
      const confirmed = window.confirm('Remove all stored LLM API keys from this browser?')
      if (!confirmed) {
        return
      }
    }
    clearAllKeys()
  }, [clearAllKeys])

  const { addOrUpdateSession, loadSession, selectSession, deleteSession } = useAgentSessions({
    store,
    sessionStorageKey,
    activeAgent: ACTIVE_AGENT,
    lastLoadedSessionRef,
    expectedUrlSessionIdRef,
  })

  useSessionUrlSync({
    store,
    searchParams,
    loadSession,
    lastLoadedSessionRef,
    expectedUrlSessionIdRef,
  })



  const { clearMidAnchor } = useMidAnchorScroll(store.messages.length)

  /**
   * Start a new conversation without immediately creating a session id.
   * Clears state and removes `sid` from the URL. A `sid` will be created
   * lazily on the first send.
   */
  const startNewConversation = () => {
    // Do NOT create a new session. Clear state and show welcome.
    runInAction(() => {
      store.sessionId = null
      store.messages = []
      store.input = ''
      store.loading = false
      store.historyLoading = false
    })
    const url = new URL(window.location.href)
    url.searchParams.delete('sid')
    const newUrl = url.pathname + (url.search || '') + (url.hash || '')
    // Push a history entry to allow going back to previous session
    try { window.history.pushState(null, '', newUrl) } catch { }
    expectedUrlSessionIdRef.current = null
    setTopicHashInUrl('')
  }

  // Handle topic update from assistant messages
  const handleTopicUpdate = useCallback((topic: string) => {
    if (store.sessionId) {
      addOrUpdateSession(store.sessionId, topic, ACTIVE_AGENT)
      // Reflect topic in URL hash
      setTopicHashInUrl(topic)
    }
  }, [store.sessionId, addOrUpdateSession])

  const { send } = useA2AStream({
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
    activeAgent: ACTIVE_AGENT,
  })

  const activeSession = store.sessions.find((session) => session.id === store.sessionId)
  const activeSessionTitle =
    activeSession?.name?.trim() || (store.sessionId ? `Chat ${store.sessionId.slice(0, 4)}` : 'New conversation')
  const messageStatusLabel =
    store.messages.length > 0
      ? `${store.messages.length} ${store.messages.length === 1 ? 'message' : 'messages'}`
      : 'Ready when you are'
  const activeSessionAgent: AgentKind = ACTIVE_AGENT

  useEffect(() => {
    const q = searchParams.get('q')
    if (!q || hasProcessedQRef.current) return
    hasProcessedQRef.current = true
    const text = q.trim()
    if (!text) return
    runInAction(() => { store.input = text })
    void send(text)
    try {
      const url = new URL(window.location.href)
      url.searchParams.delete('q')
      window.history.replaceState(null, '', url.pathname + url.search)
    } catch {}
  }, [searchParams, send])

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

  const { isInitialLoading, showWelcomeScreen, activePresetQuestions, showPresetQuestions, placeholderText } = useWelcomeState({
    historyLoading: store.historyLoading,
    messagesLength: store.messages.length,
    inputValue: store.input,
    presetQuestions: PRESET_QUESTIONS,
  })

  useWelcomeInputFocus(showWelcomeScreen, textareaRef, setIsInputFocused)

  const { handlePresetQuestionSelect } = usePresetQuestions({ store, textareaRef, send })

  const sessionButtonBaseClass = isSageTheme
    ? '!text-white hover:!text-white data-[active=true]:!text-white data-[active=true]:hover:!text-white'
    : 'text-default-base hover:text-default-base data-[active=true]:text-[#BAE9F4] data-[active=true]:hover:text-[#BAE9F4]'
  const sessionButtonClass = `${sessionButtonBaseClass} data-[active=true]:bg-default-active data-[state=open]:bg-default-active transition-colors`

  /**
   * Render the message input area using the modular SearchInputArea component.
   * Keeps behavior and styling aligned with the original implementation.
   */
  const renderInputArea = (variant: 'welcome' | 'chat') => {
    return (
      <SearchInputArea
        variant={variant}
        input={store.input}
        setInput={(val) => {
          runInAction(() => { store.input = val })
        }}
        loading={store.loading}
        isSageTheme={isSageTheme}
        isInputFocused={isInputFocused}
        setIsInputFocused={setIsInputFocused}
        textareaRef={textareaRef}
        isComposingRef={isComposingRef}
        placeholderText={placeholderText}
        showPresetQuestions={showPresetQuestions}
        activePresetQuestions={activePresetQuestions}
        chatBrandName={chatBrandName}
        onPresetQuestionSelect={handlePresetQuestionSelect}
        onSend={(overrideText) => { if (overrideText) { void send(overrideText) } else { void send() } }}
      />
    )
  }

  const appendToInput = useCallback((text: string) => {
    runInAction(() => { store.input = `${store.input}${text}` })
    textareaRef.current?.focus()
  }, [store, textareaRef])

  return (
    <>
      <Sidebar className={`border-r border-border/60 text-default-base ${isSageTheme ? 'bg-brand-surface-primary' : 'bg-card'}`}>
        <SidebarHeader className="">
          <div className={`flex items-center rounded-lg px-2 py-2 ${isSageTheme ? 'w-full justify-center' : 'gap-3'}`}>
            { isSageTheme ? (
              <Image
                src="/logo-sage.png"
                alt="Sage logo"
                width={ 160 }
                height={ 40 }
                className="h-8 w-auto"
                priority
              />
            ) : (
              <>
                <Image src={isII2025Theme ? "/logo-ii-2025.png" : "/logo-default.png" } alt="II-Agent Logo" width={ 40 } height={ 40 } />
                <div className="flex flex-col">
                  <span className="text-sm font-semibold tracking-tight text-foreground">
                    <span className='relative text-default-highlight dark:text-[#ffffff]'>
                      II-Commons
                      <span className="text-default-highlight dark:text-[#ffffff] text-[8px] absolute -right-6 -top-1">BETA</span>
                    </span>
                  </span>
                </div>
              </>
            ) }
          </div>
          <Button
            onClick={ startNewConversation }
            className="w-full justify-center gap-2 bg-brand-accent text-background hover:bg-brand-accent/85"
          >
            <Edit className="h-4 w-4" />
            New Chat
          </Button>
        </SidebarHeader>
        <SidebarContent className="scrollbar-custom">
          <SessionsList
            label="Recent conversations"
            sessionsLoading={store.sessionsLoading}
            sessions={store.sessions}
            currentSessionId={store.sessionId}
            selectSession={selectSession}
            deleteSession={deleteSession}
            sessionPendingDelete={sessionPendingDelete}
            setSessionPendingDelete={setSessionPendingDelete}
            sessionButtonClass={sessionButtonClass}
          />
        </SidebarContent>
        <SidebarFooter className={ `px-3 pb-4 ${isAuthenticated ? 'border-t border-border/60 p-2' : ''}` }>
          <AccessControls openApiKeyDialog={openApiKeyDialog} handleClearStoredKeys={handleClearStoredKeys} />
          <ApiKeyDialog
            open={isApiKeyDialogOpen}
            onOpenChange={(open) => {
              setIsApiKeyDialogOpen(open)
              if (open) {
                setIsAccountMenuOpen(false)
                setApiKeyDraft(activeKey)
              } else {
                accountMenuTriggerRef.current?.focus()
              }
            }}
            apiKeyDraft={apiKeyDraft}
            setApiKeyDraft={setApiKeyDraft}
            onSave={handleSaveApiKey}
          />
          { apiKeyError ? (
            <p className="mb-2 text-xs text-red-300">
              { apiKeyError }
            </p>
          ) : null }
          <AccountSection
            authLoading={authLoading}
            isAuthenticated={isAuthenticated}
            userDisplayName={userDisplayName}
            userSecondaryText={userSecondaryText}
            isAccountMenuOpen={isAccountMenuOpen}
            setIsAccountMenuOpen={setIsAccountMenuOpen}
            onGoDashboard={() => { router.push('/dashboard') }}
            onSignOut={() => { void handleSignOut() }}
            isSigningOut={isSigningOut}
            onLogin={() => { startLogin() }}
            accountMenuTriggerRef={accountMenuTriggerRef}
          />
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className={`${isSageTheme ? 'bg-background bg-gradient-hero' : 'bg-background'} text-default-base h-screen`}>
        { isInitialLoading ? (
          <InitialLoading />
        ) : showWelcomeScreen ? (
          <div className="flex flex-1 min-h-0 flex-col">
            <div className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-border/60 bg-background/95 px-6 backdrop-blur">
              <SidebarTrigger className="-ml-1 rounded-lg border border-border/60 text-default-base hover:bg-muted/30 dark:text-[#CFFAFE] dark:hover:text-[#CFFAFE] dark:[&_svg]:text-[#CFFAFE]" />
            </div>
            <div className="flex flex-1 flex-col items-center justify-center px-6 py-16">
              <div className="w-full max-w-3xl space-y-6">
                <div className="space-y-2 text-left">
                  <h1 className="theme-hero-text text-4xl font-semibold md:text-5xl">Hello,</h1>
                  <p className="theme-hero-text text-xl">What can I do for you today?</p>
                </div>
                { renderInputArea('welcome') }
              </div>
            </div>
          </div>
        ) : (
          <div className='h-full'>
            <ConversationHeader
              isEditingTitle={isEditingTitle}
              activeSessionTitle={activeSessionTitle}
              draftSessionTitle={draftSessionTitle}
              setDraftSessionTitle={setDraftSessionTitle}
              commitTitleEdit={commitSessionTitle}
              cancelTitleEdit={cancelSessionTitleEdit}
              sessionTitlePlaceholder={sessionTitlePlaceholder}
              messageStatusLabel={messageStatusLabel}
              titleInputRef={titleInputRef}
              titleInputSizerRef={titleInputSizerRef}
            />
            <div className="flex h-[calc(100%-64px)] flex-col">
              <Conversation
                className="flex-1 px-4 py-6 scrollbar-custom"
                contextRef={ conversationContextRef }
              >
                <ConversationContent className="mx-auto w-full max-w-4xl">
                  { store.messages.length === 0 && !store.historyLoading ? (
                    <ConversationEmptyState
                      icon={ <MessageSquare className="h-6 w-6 text-foreground" /> }
                      title="Start a conversation"
                      description="Messages will appear once you send a prompt."
                    />
                  ) : (
                    <MessageList
                      messages={ store.messages }
                      isLoading={ store.historyLoading }
                      defaultAgent={ activeSessionAgent }
                      onAppendToInput={ appendToInput }
                    />
                  ) }
                </ConversationContent>
                <ConversationScrollButton className="border-border/60 bg-card/70 text-foreground hover:bg-foreground/10" />
              </Conversation>
              { renderInputArea('chat') }
            </div>
          </div>
        ) }
      </SidebarInset>
    </>
  )
})
