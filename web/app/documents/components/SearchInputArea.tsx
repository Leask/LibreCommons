import React, { useEffect } from 'react'
import { ArrowUpIcon } from 'lucide-react'
import { PromptInput, PromptInputTextarea, PromptInputSubmit } from '@/components/ai-elements/prompt-input'

export interface SearchInputAreaProps {
  input: string
  setInput: (val: string) => void
  loading: boolean
  isSageTheme: boolean
  isInputFocused: boolean
  setIsInputFocused: (val: boolean) => void
  textareaRef: React.RefObject<HTMLTextAreaElement | null>
  placeholderText: string
  chatBrandName: string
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
    input,
    setInput,
    loading,
    isSageTheme,
    isInputFocused,
    setIsInputFocused,
    textareaRef,
    placeholderText,
    chatBrandName,
    onSend,
  } = props

  const containerRef = React.useRef<HTMLDivElement>(null)

  useEffect(() => {
    const el = containerRef.current?.querySelector(
      'textarea[name="message"]'
    ) as HTMLTextAreaElement | null
    if (el) {
      ;(textareaRef as React.MutableRefObject<HTMLTextAreaElement | null>).current = el
    }
  }, [textareaRef])

  

  useEffect(() => {
    if (!isInputFocused) {
      const el = textareaRef.current
      if (el) {
        el.style.height = 'auto'
      }
    }
  }, [isInputFocused, textareaRef])

  const outerClass = 'fixed left-0 right-0 bottom-0 z-50 pb-4 px-4'
  const collapsedWidth = 'max-w-sm'
  const expandedWidth = 'sm:max-w-lg max-w-sm'
  const widthClass = `mx-auto w-full ${isInputFocused ? expandedWidth : collapsedWidth}`
  const inputGroupBorderClass = isInputFocused
    ? (isSageTheme ? '[&_[data-slot=input-group]]:border-white' : '[&_[data-slot=input-group]]:border-brand-accent')
    : (isSageTheme ? '[&_[data-slot=input-group]]:border-white/40' : '[&_[data-slot=input-group]]:border-border/60')
  const textareaClassName = [
    `w-full resize-none bg-transparent px-4 py-3 text-sm focus:outline-none focus:ring-0`,
    isInputFocused ? 'min-h-16' : 'min-h-8',
    isSageTheme ? 'text-white placeholder:text-white/70' : 'text-foreground placeholder:text-muted-foreground',
  ].join(' ')
  const trimmedInput = input.trim()

  return (
    <div className={outerClass}>
      <div className={`${widthClass} transition-all duration-300 ease-in-out`}>
        
        <div className={`relative w-full p-2 rounded-2xl border bg-card/90 shadow-lg shadow-black/10 transition-all duration-300 ease-in-out`} ref={containerRef}>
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
              AI may be inaccurate or incomplete and is provided for
              general information only. It is not legal, medical,
              financial, tax, or other professional advice. Always
              double‑check outputs and consult a qualified professional
              before relying on them.
            </div>
            <div className="mt-1 text-center text-xs text-default-hint">
              By chatting with {chatBrandName}, you agree to our{' '}
              <a
                href="/terms-of-use"
                target="_blank"
                rel="noopener noreferrer"
                className="underline hover:text-current"
              >
                Terms
              </a>.
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
