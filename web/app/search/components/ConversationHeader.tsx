import React, { useLayoutEffect, useMemo } from 'react'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { Button } from '@/components/ui/button'

export interface ConversationHeaderProps {
  isEditingTitle: boolean
  activeSessionTitle: string
  draftSessionTitle: string
  setDraftSessionTitle: (v: string) => void
  commitTitleEdit: () => void
  cancelTitleEdit: () => void
  sessionTitlePlaceholder: string
  messageStatusLabel: string
  titleInputRef: React.RefObject<HTMLInputElement | null>
  titleInputSizerRef: React.RefObject<HTMLSpanElement | null>
}

/**
 * Displays the conversation header with editable title and message status.
 * Mirrors the original AgentClient header markup and behavior, including:
 * - Sticky header layout and SidebarTrigger.
 * - Title edit mode with input auto-sizing using a hidden sizer span.
 * - Cancel/Save controls and keyboard handlers (Enter/Escape).
 */
export default function ConversationHeader(props: ConversationHeaderProps) {
  const {
    isEditingTitle,
    activeSessionTitle,
    draftSessionTitle,
    setDraftSessionTitle,
    commitTitleEdit,
    cancelTitleEdit,
    sessionTitlePlaceholder,
    messageStatusLabel,
    titleInputRef,
    titleInputSizerRef,
  } = props

  const displayTitle = useMemo(() => activeSessionTitle || 'New conversation', [activeSessionTitle])

  // Auto-size the input using the hidden sizer span to match original behavior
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
  }, [draftSessionTitle, isEditingTitle, titleInputRef, titleInputSizerRef])

  return (
    <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b border-border/60 bg-background/95 px-4 backdrop-blur">
      <SidebarTrigger className="-ml-1 rounded-lg border border-border/60 text-default-base hover:bg-muted/30 dark:text-[#CFFAFE] dark:hover:text-[#CFFAFE] dark:[&_svg]:text-[#CFFAFE]" />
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
                    commitTitleEdit()
                  } else if (event.key === 'Escape') {
                    event.preventDefault()
                    cancelTitleEdit()
                  }
                }}
                placeholder={sessionTitlePlaceholder}
                className="w-full border-b border-border/40 bg-transparent text-sm font-semibold text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-0"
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
            <span className="flex-1 truncate text-sm font-semibold text-foreground">
              {displayTitle}
            </span>
          )}
          {isEditingTitle ? (
            <div className="flex shrink-0 items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 px-2 text-xs text-brand-accent border border-transparent hover:border-border/30 hover:text-foreground/70 hover:bg-transparent"
                onClick={cancelTitleEdit}
              >
                Cancel
              </Button>
              <Button
                type="button"
                size="sm"
                className="h-7 px-2 text-xs bg-foreground/10 text-foreground hover:bg-foreground/20"
                onClick={commitTitleEdit}
              >
                Save
              </Button>
            </div>
          ) : null}
        </div>
        <span className="text-xs text-muted-foreground dark:text-[#67E8F9B3]">{messageStatusLabel}</span>
      </div>
    </header>
  )
}
