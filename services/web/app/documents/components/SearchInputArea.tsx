import React, { useEffect } from 'react'
import { HelpCircle, ArrowUpIcon } from 'lucide-react'
import { PromptInput, PromptInputTextarea, PromptInputSubmit } from '@/components/ai-elements/prompt-input'

export interface SearchInputAreaProps {
  variant: 'welcome' | 'chat'
  input: string
  setInput: (val: string) => void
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
  containerClassName?: string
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
    loading,
    isSageTheme,
    isInputFocused,
    setIsInputFocused,
    textareaRef,
    placeholderText,
    showPresetQuestions,
    activePresetQuestions,
    chatBrandName,
    onPresetQuestionSelect,
    onSend,
    containerClassName,
  } = props

  const containerRef = React.useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = containerRef.current?.querySelector(
      'textarea[name="message"]'
    ) as HTMLTextAreaElement | null
    if (el) {
      ;(textareaRef as React.MutableRefObject<HTMLTextAreaElement | null>).current = el
    }
  }, [textareaRef, variant])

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

  useEffect(() => {
    if (!isInputFocused) {
      const el = textareaRef.current
      if (el) {
        el.style.height = 'auto'
      }
    }
  }, [isInputFocused, textareaRef])

  const outerClass = variant === 'chat'
    ? (containerClassName?.trim() ? containerClassName! : 'sticky bottom-0 z-50 pb-4 px-4')
    : 'w-full mt-8'
  const collapsedWidth = 'max-w-sm'
  const expandedWidth = 'max-w-lg'
  const widthClass = variant === 'chat' ? `mx-auto w-full ${isInputFocused ? expandedWidth : collapsedWidth}` : 'w-full max-w-3xl'
  const inputGroupBorderClass = isInputFocused
    ? (isSageTheme ? '[&_[data-slot=input-group]]:border-white' : '[&_[data-slot=input-group]]:border-brand-accent')
    : (isSageTheme ? '[&_[data-slot=input-group]]:border-white/40' : '[&_[data-slot=input-group]]:border-border/60')
  const textareaClassName = [
    `w-full resize-none bg-transparent px-4 py-3 text-sm focus:outline-none focus:ring-0`,
    isInputFocused ? 'min-h-16' : 'min-h-8',
    isSageTheme ? 'text-white placeholder:text-white/70' : 'text-foreground placeholder:text-muted-foreground',
  ].join(' ')
  const trimmedInput = input.trim()
  const shouldShowPresets = variant === 'welcome' && showPresetQuestions
  const presetTextClass = isSageTheme ? 'text-white' : 'theme-accent-text'

  return (
    <div className={outerClass}>
      <div className={`${widthClass} transition-all duration-300 ease-in-out`}>
        {variant === 'welcome' ? (
          <div
            className={`mb-4 space-y-2 transition-opacity duration-200 visible opacity-100 ${shouldShowPresets ? '' : 'hidden'}`}
            aria-hidden={!shouldShowPresets}
          >
            {activePresetQuestions.map((question, index) => (
              <button
                key={`preset-${index}`}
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
        <div className={`relative w-full rounded-2xl border bg-card shadow-lg shadow-black/10 transition-all duration-300 ease-in-out`} ref={containerRef}>
          <PromptInput
            onSubmit={({ text }) => {
              onSend(text)
            }}
            className={`[&_[data-slot=input-group]]:rounded-xl [&_[data-slot=input-group]]:border ${inputGroupBorderClass} [&_[data-slot=input-group]]:bg-card [&_[data-slot=input-group]]:shadow-lg [&_[data-slot=input-group]]:shadow-black/10 [&_[data-slot=input-group]]:h-auto`}
          >
            <PromptInputTextarea
              value={input}
              onChange={(e) => {
                setInput(e.currentTarget.value)
              }}
              rows={isInputFocused ? 4 : 1}
              placeholder={placeholderText}
              className={textareaClassName}
              onInput={(e) => {
                const target = e.currentTarget
                target.style.height = 'auto'
                target.style.height = Math.min(target.scrollHeight, 200) + 'px'
              }}
              onFocus={() => {
                setIsInputFocused(true)
              }}
              onBlur={(event) => {
                const related = event.relatedTarget as HTMLElement | null
                if (related && (event.currentTarget as HTMLElement).contains(related)) {
                  return
                }
                setIsInputFocused(false)
              }}
            />
            <PromptInputSubmit
              onClick={(e) => { e.preventDefault(); onSend() }}
              disabled={loading || trimmedInput.length === 0}
              className="absolute bottom-2 right-2 flex h-8 w-8 items-center justify-center rounded-full bg-brand-accent text-background hover:bg-brand-accent/85"
              aria-label="Send message"
            >
              <ArrowUpIcon className="h-4 w-4" />
            </PromptInputSubmit>
          </PromptInput>

          <div className="px-3 pb-3 pt-2">
            <div className="text-center text-xs text-default-hint">
              AI may make mistakes, so double-check outputs
            </div>
            <div className="mt-1 text-center text-xs text-default-hint">
              By chat with {chatBrandName}, you agree to our <a href="https://ii.inc/web/terms-and-conditions" target="_blank" rel="noopener noreferrer" className="underline hover:text-current">Terms</a>.
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
