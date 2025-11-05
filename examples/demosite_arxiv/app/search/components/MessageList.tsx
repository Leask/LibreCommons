'use client'

import { useCallback, type ComponentPropsWithoutRef, type ReactNode } from 'react'
import { observer } from 'mobx-react-lite'
import ReactMarkdown from 'react-markdown'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
import { FileText, HeartPulse, type LucideIcon } from 'lucide-react'
import type { ChatMessage, AgentKind } from '../types'
import { defaultMarkdownText, robustMarkdownText, extractPaperHash, setMidHashInUrl } from '../lib'

const agentDisplayMeta: Record<AgentKind, { label: string; Icon: LucideIcon }> = {
  arxiv: { label: 'arXiv Agent', Icon: FileText },
  pubmed: { label: 'PubMed Agent', Icon: HeartPulse },
}

/**
 * Renders the chat message list with agent labels, markdown support, and
 * optional loading state. Extracts paper hashes to render thumbnails.
 */
export const MessageList = observer(({
  messages,
  markdownExtractionMode = 'default',
  isLoading = false,
  defaultAgent = 'arxiv' as AgentKind,
}: {
  messages: ChatMessage[],
  markdownExtractionMode?: 'default' | 'robust',
  isLoading?: boolean,
  defaultAgent?: AgentKind,
}) => {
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
      { showLoadingBanner && (
        <div className="flex justify-center pt-2">
          <div className="flex items-center gap-2 rounded-full bg-brand-accent/10 px-3 py-1 text-xs text-foreground">
            <div className="h-2 w-2 rounded-full bg-brand-accent/70 animate-ping" />
            <span>Refreshing conversation…</span>
          </div>
        </div>
      ) }

      { showLoadingSkeleton
        ? (
          <div className="space-y-6">
            { [
              { role: 'assistant' as const, lineWidths: ['w-28', 'w-64', 'w-52'] },
              { role: 'user' as const, lineWidths: ['w-40', 'w-56'] },
              { role: 'assistant' as const, lineWidths: ['w-24', 'w-48', 'w-40'] },
            ].map((skeleton, index) => {
              const isUserSkeleton = skeleton.role === 'user'
              return (
                <div
                  key={ `skeleton-${index}` }
                  className={ `flex w-full ${isUserSkeleton ? 'justify-end' : 'justify-start'}` }
                >
                  <div
                    className={ `flex w-full max-w-3xl flex-col gap-2 ${isUserSkeleton ? 'items-end text-right' : 'items-start text-left'}` }
                  >
                    { !isUserSkeleton && (
                      <div className="flex items-center gap-2 text-xs text-muted-foreground">
                        <div className="h-3.5 w-3.5 rounded-full bg-foreground/10" />
                        <div className="h-3 w-24 rounded bg-foreground/10 animate-pulse" />
                      </div>
                    ) }
                    <div
                      className={ `inline-flex w-fit max-w-full rounded-2xl px-4 py-3 ${isUserSkeleton ? 'bg-card/80' : 'bg-foreground/5'} animate-pulse` }
                    >
                      <div className="flex flex-col gap-2">
                        { skeleton.lineWidths.map((width, lineIdx) => (
                          <div
                            key={ `skeleton-${index}-line-${lineIdx}` }
                            className={ `h-3 rounded ${isUserSkeleton ? 'bg-foreground/20' : 'bg-foreground/10'} ${width}` }
                          />
                        )) }
                      </div>
                    </div>
                    <div className={ `h-3 w-16 rounded ${isUserSkeleton ? 'bg-foreground/15' : 'bg-foreground/8'} animate-pulse` } />
                  </div>
                </div>
              )
            }) }
          </div>
        )
        : messages.map((m, idx) => {
          const isUser = m.role === 'user'
          const messageNumber = idx + 1
          const agentKey = !isUser ? (m.agent ?? defaultAgent) : undefined
          const agentMeta = !isUser && agentKey ? agentDisplayMeta[agentKey] : null

          const content =
            m.role === 'assistant'
              ? m.content === 'Processing...'
                ? (
                  <div className="flex items-center gap-2">
                    <div className="flex space-x-1">
                      <div className="w-2 h-2 bg-brand-accent rounded-full animate-bounce" />
                      <div className="w-2 h-2 bg-brand-accent rounded-full animate-bounce" style={ { animationDelay: '0.1s' } } />
                      <div className="w-2 h-2 bg-brand-accent rounded-full animate-bounce" style={ { animationDelay: '0.2s' } } />
                    </div>
                    <span className="text-sm text-foreground dark:text-white">Processing...</span>
                  </div>
                )
                : (
                  <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-p:text-foreground dark:prose-p:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white prose-code:bg-[hsl(var(--muted))]/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-[hsl(var(--muted))]/30 prose-pre:text-foreground dark:prose-pre:text-white prose-pre:border prose-pre:border-brand-accent/20 prose-blockquote:text-foreground dark:prose-blockquote:text-white prose-blockquote:border-l-brand-accent/50 prose-a:text-brand-accent prose-a:no-underline hover:prose-a:underline prose-ul:text-foreground dark:prose-ul:text-white prose-ol:text-foreground dark:prose-ol:text-white prose-li:text-foreground dark:prose-li:text-white prose-ul:marker:text-brand-accent prose-ol:marker:text-brand-accent">
                    <ReactMarkdown
                      components={ {
                        a: ({ href, children, className, ...props }) => (
                          <a
                            href={ href }
                            target="_blank"
                            rel="noopener noreferrer"
                            className={ `${className ? className + ' ' : ''}text-brand-accent hover:underline` }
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
                      } }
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
                { !isUser && agentMeta && (
                  <div className="flex items-center gap-1.5 text-xs font-semibold tracking-wide text-foreground dark:text-white">
                    <agentMeta.Icon className="h-3.5 w-3.5 text-foreground dark:text-white" />
                    <span>{ agentMeta.label }</span>
                  </div>
                ) }
                { isUser
                  ? (
                    <div className="flex w-full justify-end">
                      <div className="inline-flex w-fit max-w-full text-left sm:max-w-[70%] rounded-2xl bg-card/80 px-4 py-3 text-sm text-foreground dark:text-white">
                        { content }
                      </div>
                    </div>
                  )
                  : (
                    <div className="w-full max-w-full text-sm leading-relaxed text-foreground dark:text-white">
                      { content }
                    </div>
                  ) }
                <div
                  className={ `mt-1 text-xs cursor-pointer transition-colors text-foreground dark:text-white ${alignmentClass}` }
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
    </div>
  )
})