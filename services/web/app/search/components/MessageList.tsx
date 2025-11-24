'use client'

import { useCallback, useState, Children, createContext, useContext, type ComponentPropsWithoutRef } from 'react'
import { observer } from 'mobx-react-lite'
import ReactMarkdown from 'react-markdown'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
import { FileText, type LucideIcon } from 'lucide-react'
import type { ChatMessage, AgentKind } from '../types'
import { extractMarkdownText, extractPaperHash, setMidHashInUrl, extractUuidFromChildren } from '../lib'
import { api, buildArxivIdentifier, buildPubmedIdentifier } from '@/lib/api'

/**
 * PaperBlockContext
 * Carries paper hash and whether authors expansion is enabled for the current list block (UL).
 */
type PaperBlockSource = 'none' | 'arxiv' | 'pubmed'
type PaperBlockContextValue = {
  source: PaperBlockSource
  paperHash: string | null
  pubmedUuid: string | null
  enableAuthorsExpand: boolean
}

const PaperBlockContext = createContext<PaperBlockContextValue>({
  source: 'none',
  paperHash: null,
  pubmedUuid: null,
  enableAuthorsExpand: false,
})

/**
 * UlWithPaperContext
 * UL override that parses its children to determine if it contains both a paper hash
 * and an Authors line with ellipsis. If both are present, provides context to enable
 * authors expansion and expose the hash to child list items.
 */
function UlWithPaperContext({ children, ...props }: ComponentPropsWithoutRef<'ul'>) {
  const blockText = extractMarkdownText(children)
  const hash = extractPaperHash(blockText) || null
  const hasAuthorsEllipsis = /(^|[\n\r])\s*-?\s*Authors:\s*.*\.\.\./i.test(blockText)
  const uuidFromChildren = extractUuidFromChildren(children)
  const uuidMatch = blockText.match(/\/md\/([0-9a-fA-F-]{36})|\/md\/([0-9a-fA-F-]{36})/)
  const uuidFromText = uuidMatch ? (uuidMatch[1] || uuidMatch[2]) : null
  const pubmedUuid = uuidFromChildren || uuidFromText

  let value: PaperBlockContextValue = {
    source: 'none',
    paperHash: null,
    pubmedUuid: null,
    enableAuthorsExpand: false,
  }

  if (hasAuthorsEllipsis && hash) {
    value = { source: 'arxiv', paperHash: hash, pubmedUuid: null, enableAuthorsExpand: true }
  } else if (hasAuthorsEllipsis && pubmedUuid) {
    value = { source: 'pubmed', paperHash: null, pubmedUuid, enableAuthorsExpand: true }
  }

  return (
    <PaperBlockContext.Provider value={ value }>
      <ul { ...props }>{ children }</ul>
    </PaperBlockContext.Provider>
  )
}

const agentDisplayMeta: Record<AgentKind, { label: string; Icon: LucideIcon }> = {
  iic: { label: 'Research Agent', Icon: FileText },
}

export const MessageList = observer(({
  messages,
  isLoading = false,
  defaultAgent = 'iic' as AgentKind,
}: {
  messages: ChatMessage[],
  isLoading?: boolean,
  defaultAgent?: AgentKind,
}) => {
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
                        ul: (props) => <UlWithPaperContext { ...props } />,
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
                          const hashInLi = extractPaperHash(text)
                          // Render thumbnails for any list item that contains a hash.
                          if (text.includes('Hash:') && hashInLi) {
                            return (
                              <ScrollableThumbnails hash={ hashInLi } paperTitle='Paper Preview' maxThumbnails={ 8 } />
                            )
                          }

                          // Detect an Authors line that is truncated with an ellipsis and make the ellipsis clickable.
                          const isAuthorsLine = /^\s*Authors:\s*/i.test(text)
                          const hasEllipsis = text.includes('...')
                          const { source, paperHash: hashFromUl, pubmedUuid, enableAuthorsExpand } = (() => {
                            const ctx = useContext(PaperBlockContext)
                            return { source: ctx.source, paperHash: ctx.paperHash, pubmedUuid: ctx.pubmedUuid, enableAuthorsExpand: ctx.enableAuthorsExpand }
                          })()
                          if (isAuthorsLine && hasEllipsis && enableAuthorsExpand) {
                            if (source === 'arxiv') {
                              return (
                                <AuthorsLine
                                  { ...props }
                                  originalChildren={ children }
                                  paperHash={ hashInLi || hashFromUl }
                                />
                              )
                            }
                            if (source === 'pubmed' && pubmedUuid) {
                              return (
                                <PubmedAuthorsLine
                                  { ...props }
                                  originalChildren={ children }
                                  uuid={ pubmedUuid }
                                />
                              )
                            }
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

/**
 * AuthorsLine
 * Renders an "Authors:" list item that contains an ellipsis ("...") as a clickable element.
 * When clicked, it fetches the full list of authors using the paper hash and replaces
 * the truncated authors with a complete list of author links (each linking to arXiv author search).
 */
function AuthorsLine({
  originalChildren,
  paperHash,
  ...props
}: {
  originalChildren: React.ReactNode
  paperHash?: string | null
} & ComponentPropsWithoutRef<'li'>) {
  const [expanded, setExpanded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [authors, setAuthors] = useState<string[] | null>(null)

  /**
   * handleExpand
   * Fetches paper metadata by hash to obtain the full authors list and switches to the expanded view.
   */
  const handleExpand = useCallback(async () => {
    if (!paperHash || loading) return
    try {
      setLoading(true)
      setError(null)
      const identifier = buildArxivIdentifier(paperHash, 'hash')
      const resp = await api.meta.fetchByIdentifier(identifier)
      if (!resp.ok) {
        const body = await resp.text().catch(() => '')
        throw new Error(`Failed to fetch authors (${resp.status}): ${body}`)
      }
      const data = await resp.json().catch(() => ({})) as any
      const fullAuthors: string[] = Array.isArray(data?.paper?.authors) ? data.paper.authors : []
      setAuthors(fullAuthors)
      setExpanded(true)
    } catch (e: unknown) {
      setError((e as Error)?.message || 'Unable to load authors')
    } finally {
      setLoading(false)
    }
  }, [paperHash, loading])

  // Expanded view: render complete authors list as links.
  if (expanded && authors && authors.length > 0) {
    return (
      <li { ...props }>
        <span className="font-medium">Authors:</span>{' '}
        { authors.map((name, idx) => (
          <span key={`author-${idx}`}>
            <a
              href={ api.arxiv.authorSearchUrl(name) }
              target="_blank"
              rel="noopener noreferrer"
              className="text-brand-accent hover:underline"
            >
              { name }
            </a>
            { idx < authors.length - 1 ? ', ' : '' }
          </span>
        )) }
      </li>
    )
  }

  // Loading or error states while keeping original content visible.
  if (loading) {
    return (
      <li { ...props }>
        { /* Keep the original truncated content, show a subtle loading indicator next to ellipsis */ }
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-muted-foreground">Loading authors…</span>
      </li>
    )
  }

  if (error) {
    return (
      <li { ...props }>
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-destructive">{ error }</span>
      </li>
    )
  }

  // Default (collapsed) view: replace raw ellipsis "..." with a clickable element.
  const replaced = Children.toArray(originalChildren).map((child, i) => {
    if (typeof child === 'string' && child.includes('...')) {
      const parts = child.split('...')
      return (
        <span key={`parts-${i}`}>
          { parts[0] }
          <button
            type="button"
            onClick={ handleExpand }
            className="px-1 text-brand-accent hover:underline"
            title={ paperHash ? 'Show all authors' : 'Paper hash not found' }
            disabled={ !paperHash }
          >
            ...
          </button>
          { parts.slice(1).join('...') }
        </span>
      )
    }
    return <span key={`child-${i}`}>{ child }</span>
  })

  return (
    <li { ...props }>
      { replaced }
    </li>
  )
}

/**
 * PubmedAuthorsLine
 * Renders an "Authors:" list item (with ellipsis) that expands by fetching
 * PubMed article metadata using a UUID. The expanded view shows author names
 * as plain text (no hyperlinks), separated by commas.
 */
function PubmedAuthorsLine({
  originalChildren,
  uuid,
  ...props
}: {
  originalChildren: React.ReactNode
  uuid?: string | null
} & ComponentPropsWithoutRef<'li'>) {
  const [expanded, setExpanded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [authors, setAuthors] = useState<string[] | null>(null)

  /**
   * handleExpand
   * Fetches article metadata from PubMed by UUID and extracts the full authors list.
   */
  const handleExpand = useCallback(async () => {
    if (!uuid || loading) return
    try {
      setLoading(true)
      setError(null)
      const identifier = buildPubmedIdentifier(uuid, 'uuid')
      const resp = await api.meta.fetchByIdentifier(identifier)
      if (!resp.ok) {
        const body = await resp.text().catch(() => '')
        throw new Error(`Failed to fetch PubMed authors (${resp.status}): ${body}`)
      }
      const data = await resp.json().catch(() => ({})) as any
      // Try several common shapes to extract authors.
      const fromPaper = Array.isArray(data?.paper?.authors) ? data.paper.authors : null
      const fromArticle = Array.isArray(data?.article?.authors) ? data.article.authors : null
      const fromRoot = Array.isArray(data?.authors) ? data.authors : null
      const fullAuthors: string[] = fromPaper || fromArticle || fromRoot || []
      setAuthors(fullAuthors)
      setExpanded(true)
    } catch (e: unknown) {
      setError((e as Error)?.message || 'Unable to load PubMed authors')
    } finally {
      setLoading(false)
    }
  }, [uuid, loading])

  // Expanded view: render complete authors list as plain text.
  if (expanded && authors && authors.length > 0) {
    return (
      <li { ...props }>
        <span className="font-medium">Authors:</span>{' '}
        { authors.map((name, idx) => (
          <span key={`pm-author-${idx}`}>
            { name }
            { idx < authors.length - 1 ? ', ' : '' }
          </span>
        )) }
      </li>
    )
  }

  // Loading or error states while keeping original content visible.
  if (loading) {
    return (
      <li { ...props }>
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`pm-orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-muted-foreground">Loading authors…</span>
      </li>
    )
  }

  if (error) {
    return (
      <li { ...props }>
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`pm-orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-destructive">{ error }</span>
      </li>
    )
  }

  // Default (collapsed) view: replace raw ellipsis "..." with a clickable element.
  const replaced = Children.toArray(originalChildren).map((child, i) => {
    if (typeof child === 'string' && child.includes('...')) {
      const parts = child.split('...')
      return (
        <span key={`pm-parts-${i}`}>
          { parts[0] }
          <button
            type="button"
            onClick={ handleExpand }
            className="px-1 text-brand-accent hover:underline"
            title={ uuid ? 'Show all authors' : 'Article UUID not found' }
            disabled={ !uuid }
          >
            ...
          </button>
          { parts.slice(1).join('...') }
        </span>
      )
    }
    return <span key={`pm-child-${i}`}>{ child }</span>
  })

  return (
    <li { ...props }>
      { replaced }
    </li>
  )
}
