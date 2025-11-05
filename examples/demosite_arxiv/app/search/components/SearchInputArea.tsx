import React, { useEffect } from 'react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Button } from '@/components/ui/button'
import { HelpCircle, FileText, HeartPulse } from 'lucide-react'

import type { AgentKind } from '../types'

export interface SearchInputAreaProps {
  variant: 'welcome' | 'chat'
  input: string
  setInput: (val: string) => void
  activeAgent: AgentKind
  setActiveAgent: (agent: AgentKind) => void
  loading: boolean
  isSageTheme: boolean
  isInputFocused: boolean
  setIsInputFocused: (val: boolean) => void
  textareaRef: React.RefObject<HTMLTextAreaElement>
  isComposingRef: React.MutableRefObject<boolean>
  placeholderText: string
  showPresetQuestions: boolean
  activePresetQuestions: string[]
  chatBrandName: string
  onPresetQuestionSelect: (question: string) => void
  onSend: (overrideText?: string) => void
}

/**
 * Renders the message input area used in both welcome and chat views.
 * It keeps behavior identical to the original implementation, including
 * IME composition handling, Enter-to-send, agent switching tabs, and
 * preset question shortcuts in the welcome view.
 */
export default function SearchInputArea(props: SearchInputAreaProps) {
  const {
    variant,
    input,
    setInput,
    activeAgent,
    setActiveAgent,
    loading,
    isSageTheme,
    isInputFocused,
    setIsInputFocused,
    textareaRef,
    isComposingRef,
    placeholderText,
    showPresetQuestions,
    activePresetQuestions,
    chatBrandName,
    onPresetQuestionSelect,
    onSend,
  } = props

  // Preserve focus behavior used on welcome screen
  useEffect(() => {
    if (variant !== 'welcome') return
    const textarea = textareaRef.current
    if (!textarea) return
    const frame = requestAnimationFrame(() => {
      textarea.focus()
    })
    return () => cancelAnimationFrame(frame)
  }, [variant, textareaRef])

  const outerClass = variant === 'chat' ? 'sticky bottom-0 z-20 pb-4 px-4 backdrop-blur' : 'w-full mt-8'
  const widthClass = variant === 'chat' ? 'mx-auto w-full max-w-4xl' : 'w-full max-w-3xl'
  const borderClass = isInputFocused
    ? (isSageTheme ? 'border-white' : 'border-brand-accent')
    : (isSageTheme ? 'border-white/40' : 'border-border/60')
  const textareaClassName = [
    'w-full resize-none bg-transparent p-4 pb-12 text-sm focus:outline-none focus:ring-0',
    isSageTheme ? 'text-white placeholder:text-white/70' : 'text-foreground placeholder:text-muted-foreground',
  ].join(' ')
  const tabsBaseTextClass = isSageTheme ? 'text-white' : 'text-muted-foreground'
  const tabsTriggerTextClass = isSageTheme ? 'text-white hover:text-white' : 'text-muted-foreground'
  const trimmedInput = input.trim()
  const shouldShowPresets = variant === 'welcome' && showPresetQuestions
  const presetTextClass = isSageTheme ? 'text-white' : 'theme-accent-text'

  return (
    <div className={outerClass}>
      <div className={widthClass}>
        <div className={`relative w-full rounded-xl border ${borderClass} bg-card/60 shadow-lg shadow-black/10`}>
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => {
              setInput(e.target.value)
            }}
            placeholder={placeholderText}
            className={textareaClassName}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                const nativeEvent = e.nativeEvent as unknown as { isComposing?: boolean; keyCode?: number }
                if (nativeEvent.isComposing || nativeEvent.keyCode === 229 || isComposingRef.current) {
                  return
                }
                e.preventDefault()
                onSend()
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

          <div className={`absolute bottom-2 left-2 ${tabsBaseTextClass}`}>
            <Tabs
              value={activeAgent}
              onValueChange={(value) => {
                setActiveAgent(value as AgentKind)
                requestAnimationFrame(() => {
                  textareaRef.current?.focus()
                })
              }}
            >
              <TabsList>
                <TabsTrigger value="arxiv" className={tabsTriggerTextClass}>
                  <FileText className={`mr-2 h-4 w-4 ${tabsBaseTextClass}`} />
                  arXiv
                </TabsTrigger>
                <TabsTrigger value="pubmed" className={tabsTriggerTextClass}>
                  <HeartPulse className={`mr-2 h-4 w-4 ${tabsBaseTextClass}`} />
                  PubMed
                </TabsTrigger>
              </TabsList>
            </Tabs>
          </div>

          <Button
            onClick={() => { onSend() }}
            disabled={loading || trimmedInput.length === 0}
            className="absolute bottom-4 right-4 flex h-10 w-10 items-center justify-center rounded-full bg-brand-accent text-background hover:bg-brand-accent/85"
            aria-label="Send message"
          >
            <svg className="h-5 w-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M5 12l7-7m0 0l7 7m-7-7v14" />
            </svg>
          </Button>
        </div>

        <div className="mt-2 text-center text-xs text-default-hint">
          AI may make mistakes, so double-check outputs
        </div>
        <div className="mt-1 text-center text-xs text-default-hint">
          By chat with {chatBrandName}, you agree to our <a href="https://ii.inc/web/terms-and-conditions" target="_blank" rel="noopener noreferrer" className="underline hover:text-current">Terms</a>.
        </div>

        {variant === 'welcome' ? (
          <div
            className={`mt-4 space-y-2 transition-opacity duration-200 ${shouldShowPresets ? 'visible opacity-100' : 'invisible opacity-0 pointer-events-none'}`}
            aria-hidden={!shouldShowPresets}
          >
            {activePresetQuestions.map((question, index) => (
              <button
                key={`${activeAgent}-${index}`}
                type="button"
                onMouseDown={(event) => { event.preventDefault() }}
                onClick={() => onPresetQuestionSelect(question)}
                className={`flex w-full items-center gap-3 rounded-lg border border-border/60 bg-card/80 px-4 py-3 text-left text-sm transition hover:border-border/40 hover:bg-muted/40 ${presetTextClass}`}
              >
                <HelpCircle className={`h-4 w-4 ${presetTextClass}`} />
                <span className="flex-1">{question}</span>
              </button>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  )
}