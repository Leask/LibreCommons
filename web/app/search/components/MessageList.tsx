'use client'

import { useCallback, useState, Children, createContext, useContext, memo, type ComponentPropsWithoutRef } from 'react'
import { observer } from 'mobx-react-lite'
import ReactMarkdown from 'react-markdown'
import remarkMath from 'remark-math'
import remarkGfm from 'remark-gfm'
import rehypeKatex from 'rehype-katex'
import rehypeRaw from 'rehype-raw'
import { ScrollableThumbnails } from '@/components/ui/scrollable-thumbnails'
import { FileText, MessageSquarePlus, type LucideIcon } from 'lucide-react'
import type { ChatMessage, AgentKind } from '../types'
import { extractMarkdownText, enrichDocumentReferences, setMidHashInUrl } from '../lib'
import { api } from '@/lib/api'
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from '@/components/ui/tooltip'

const remarkPluginsConst = [remarkMath, remarkGfm]
const rehypePluginsConst = [rehypeRaw, rehypeKatex]

function toLocalTimeString(createdAt?: string): string {
  if (!createdAt) return ''
  let s = createdAt.trim()
  if (!s) return ''
  s = s.replace(/\.(\d{3})\d+$/, '.$1')
  const hasTz = /[Zz]|[+-]\d{2}:\d{2}$/.test(s)
  const d = new Date(hasTz ? s : s + 'Z')
  if (isNaN(d.getTime())) return ''
  return d.toLocaleTimeString()
}

/**
 * PaperBlockContext
 * Carries paper hash and whether authors expansion is enabled for the current list block (UL).
 */
type PaperBlockContextValue = {
  identifier: string | null
  enableAuthorsExpand: boolean
}

const PaperBlockContext = createContext<PaperBlockContextValue>({
  identifier: null,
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
  const hasAuthorsEllipsis = /(^|[\n\r])\s*-?\s*Authors:\s*.*\.\.\./i.test(blockText)
  const idMatch = blockText.match(/(^|[\n\r])\s*-?\s*ID:\s*([^\s:]+:[^\s:]+:[^\s]+)/i)
  const identifier = idMatch ? idMatch[2] : null

  const value: PaperBlockContextValue = {
    identifier,
    enableAuthorsExpand: Boolean(hasAuthorsEllipsis && identifier),
  }

  return (
    <PaperBlockContext.Provider value={ value }>
      <ul { ...props }>{ children }</ul>
    </PaperBlockContext.Provider>
  )
}

function ListItemRenderer({ children, ...props }: ComponentPropsWithoutRef<'li'>) {
  const ctx = useContext(PaperBlockContext)
  const text = extractMarkdownText(children)
  const idMatch = text.match(/(^|[\n\r])\s*-?\s*ID:\s*([^\s:]+:[^\s:]+:[^\s]+)/i)
  const identifierInLi = idMatch ? idMatch[2] : null

  const isPublishDateLine = /^\s*Publish\s*Date:\s*/i.test(text)
  if (isPublishDateLine) {
    const rest = text.replace(/^\s*Publish\s*Date:\s*/i, '')
    const m = rest.match(/^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?/) as RegExpMatchArray | null
    if (m) {
      const year = m[1]
      const month = m[2]
      const day = m[3]
      let formatted = year
      if (month && month !== '00') formatted += `-${month}`
      if (day && day !== '00' && month && month !== '00') formatted += `-${day}`
      const tail = rest.slice(m[0].length)
      return <li { ...props }>Publish Date: { formatted }{ tail ? ` ${tail}` : '' }</li>
    }
    return <li { ...props }>{ children }</li>
  }

  if (identifierInLi && /^arxiv:hash:[a-f0-9-]{32,64}$/i.test(identifierInLi)) {
    const hash = identifierInLi.split(':')[2]
    return (
      <>
        <li { ...props }>
          { children }
        </li>
        <ScrollableThumbnails hash={ hash } paperTitle='Paper Preview' maxThumbnails={ 8 } />
      </>
    )
  }

  const isAuthorsLine = /^\s*Authors:\s*/i.test(text)
  const hasEllipsis = text.includes('...')
  if (isAuthorsLine && !hasEllipsis) {
    const rest = text.replace(/^\s*Authors:\s*/i, '')
    const regex = /\[([^\]]+)\]\s*\((https?:\/\/[^\)]+)\)/g
    const matches = [...rest.matchAll(regex)]
    if (matches.length > 0) {
      const parts: React.ReactNode[] = []
      parts.push(<span className="font-medium" key="authors-label">Authors:</span>, ' ')
      let lastIndex = 0
      matches.forEach((m, idx) => {
        const before = rest.slice(lastIndex, m.index)
        if (before) parts.push(<span key={`before-${idx}`}>{ before.replace(/^[,\s]+|[,\s]+$/g, '') }</span>)
        const name = m[1]
        const url = m[2]
        parts.push(
          <a
            key={`a-${idx}`}
            href={ url }
            target="_blank"
            rel="noopener noreferrer"
            className="text-brand-accent hover:underline"
          >
            { name }
          </a>
        )
        if (idx < matches.length - 1) parts.push(', ')
        lastIndex = m.index + m[0].length
      })
      const tail = rest.slice(lastIndex)
      if (tail) parts.push(<span key="tail">{ tail }</span>)
      return <li { ...props }>{ parts }</li>
    }
  }
  if (isAuthorsLine && hasEllipsis && ctx.enableAuthorsExpand && ctx.identifier) {
    return (
      <UnifiedAuthorsLine
        { ...props }
        originalChildren={ children }
        identifier={ ctx.identifier }
      />
    )
  }

  return <li { ...props }>{ children }</li>
}

const agentDisplayMeta: Record<AgentKind, { label: string; Icon: LucideIcon }> = {
  iic: { label: 'Research Agent', Icon: FileText },
}

const AssistantMarkdown = memo(
  function AssistantMarkdown({
    content,
    onAppendToInput,
  }: {
    content: string
    onAppendToInput?: (text: string) => void
  }) {
    const processedContent = enrichDocumentReferences(content)

    return (
      <ReactMarkdown
        remarkPlugins={remarkPluginsConst}
        rehypePlugins={rehypePluginsConst}
        components={ {
          ul: (props) => <UlWithPaperContext { ...props } />,
          h2: ({ children, ...props }) => {
            const arr = Children.toArray(children)
            const anchor = arr.find((child) => {
              return typeof child === 'object' && child !== null && (child as any).type?.name === 'a'
            }) as any
            const anchorText = extractMarkdownText(anchor?.props?.children ?? [])
            const href = anchor?.props?.href as string | undefined
            const linkMarkdown = href && anchorText ? `[${anchorText}](${href})` : null
            return (
              <h2 { ...props }>
                { children }
                { linkMarkdown && onAppendToInput ? (
                  <TooltipProvider>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          onClick={ () => { onAppendToInput(linkMarkdown + '\n') } }
                          className="ml-2 inline-flex items-center justify-center rounded-md p-1"
                        >
                          <MessageSquarePlus className="h-4 w-4" />
                        </button>
                      </TooltipTrigger>
                      <TooltipContent className="bg-white text-black">
                        Add to Chat
                      </TooltipContent>
                    </Tooltip>
                  </TooltipProvider>
                ) : null }
              </h2>
            )
          },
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
            const cleaned = raw
              .replace(/Change topic to:[^\n\r]*/gi, '')
              .replace(/^\s*-\s*Article ID:[^\n\r]*$/gim, '')
              .trim()
            const idMatch = cleaned.match(/(^|[\n\r])\s*-?\s*ID:\s*([^\s:]+:[^\s:]+:[^\s]+)/i)
            const identifier = idMatch ? idMatch[2] : null
            if (identifier && /^arxiv:hash:[a-f0-9-]{32,64}$/i.test(identifier)) {
              const hash = identifier.split(':')[2]
              return (
                <div>
                  <ScrollableThumbnails hash={ hash } paperTitle='Paper Preview' maxThumbnails={ 8 } />
                </div>
              )
            }
            if (!cleaned) return null
            return <p { ...props }>{ children }</p>
          },
          li: (props) => <ListItemRenderer { ...props } />,
        } }
      >
        { processedContent }
      </ReactMarkdown>
    )
  },
  (prev, next) =>
    prev.content === next.content &&
    prev.onAppendToInput === next.onAppendToInput,
)

const UserMarkdown = memo(
  function UserMarkdown({
    content,
  }: {
    content: string
  }) {
    return (
      <ReactMarkdown
        remarkPlugins={remarkPluginsConst}
        rehypePlugins={rehypePluginsConst}
      >
        { enrichDocumentReferences(content) }
      </ReactMarkdown>
    )
  },
  (prev, next) => prev.content === next.content,
)

export const MessageList = observer(({
  messages,
  isLoading = false,
  defaultAgent = 'iic' as AgentKind,
  onAppendToInput,
}: {
  messages: ChatMessage[],
  isLoading?: boolean,
  defaultAgent?: AgentKind,
  onAppendToInput?: (text: string) => void,
}) => {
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
              ? m.content === 'Processing...' && m.status
                ? (
                  <div className="flex items-center gap-2 text-muted-foreground text-sm">
                    <div className="h-2 w-2 rounded-full bg-brand-accent animate-pulse" />
                    <span>{ m.status.label }</span>
                  </div>
                )
                : m.content === 'Processing...'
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
                    <div className="w-full hyphens-auto break-words prose prose-sm max-w-none text-foreground dark:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-p:text-foreground dark:prose-p:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white prose-code:bg-[hsl(var(--muted))]/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-[hsl(var(--muted))]/30 prose-pre:text-foreground dark:prose-pre:text-white prose-pre:border prose-pre:border-brand-accent/20 prose-blockquote:text-foreground dark:prose-blockquote:text-white prose-blockquote:border-l-brand-accent/50 prose-a:text-brand-accent prose-a:no-underline hover:prose-a:underline prose-ul:text-foreground dark:prose-ul:text-white prose-ol:text-foreground dark:prose-ol:text-white prose-li:text-foreground dark:prose-li:text-white prose-ul:marker:text-brand-accent prose-ol:marker:text-brand-accent">
                      <AssistantMarkdown content={ m.content } onAppendToInput={ onAppendToInput } />
                    </div>
                  )
              : <div className="w-full hyphens-auto break-words prose prose-sm max-w-none text-foreground dark:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-p:text-foreground dark:prose-p:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white prose-code:bg-[hsl(var(--muted))]/30 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-pre:bg-[hsl(var(--muted))]/30 prose-pre:text-foreground dark:prose-pre:text-white prose-pre:border prose-pre:border-brand-accent/20 prose-blockquote:text-foreground dark:prose-blockquote:text-white prose-blockquote:border-l-brand-accent/50 prose-a:text-brand-accent prose-a:no-underline hover:prose-a:underline prose-ul:text-foreground dark:prose-ul:text-white prose-ol:text-foreground dark:prose-ol:text-white prose-li:text-foreground dark:prose-li:text-white prose-ul:marker:text-brand-accent prose-ol:marker:text-brand-accent">
                  <UserMarkdown content={ m.content } />
                </div>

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
                  { toLocalTimeString(m.created_at) }
                </div>
              </div>
            </div>
          )
        })
      }
    </div>
  )
})


function UnifiedAuthorsLine({
  originalChildren,
  identifier,
  ...props
}: {
  originalChildren: React.ReactNode
  identifier?: string | null
} & ComponentPropsWithoutRef<'li'>) {
  const [expanded, setExpanded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [authors, setAuthors] = useState<string[] | null>(null)

  const handleExpand = useCallback(async () => {
    if (!identifier || loading) return
    try {
      setLoading(true)
      setError(null)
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
  }, [identifier, loading])

  if (expanded && authors && authors.length > 0) {
    return (
      <li { ...props }>
        <span className="font-medium">Authors:</span>{' '}
        { authors.map((name, idx) => {
          const isArxiv = Boolean(identifier && identifier.startsWith('arxiv:'))
          const isPubmed = Boolean(identifier && identifier.startsWith('pubmed:'))
          const link = isArxiv
            ? api.arxiv.authorSearchUrl(name)
            : isPubmed
              ? api.pubmed.authorSearchUrl(name)
              : null
          return (
            <span key={`uauthor-${idx}`}>
              { link ? (
                <a
                  href={ link }
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-brand-accent hover:underline"
                >
                  { name }
                </a>
              ) : (
                name
              ) }
              { idx < authors.length - 1 ? ', ' : '' }
            </span>
          )
        }) }
      </li>
    )
  }

  if (loading) {
    return (
      <li { ...props }>
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`u-orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-muted-foreground">Loading authors…</span>
      </li>
    )
  }

  if (error) {
    return (
      <li { ...props }>
        { Children.toArray(originalChildren).map((child, i) => (
          <span key={`u-orig-${i}`}>{ child }</span>
        )) }
        <span className="ml-2 text-xs text-destructive">{ error }</span>
      </li>
    )
  }

  const replaced = Children.toArray(originalChildren).map((child, i) => {
    if (typeof child === 'string' && child.includes('...')) {
      const parts = child.split('...')
      return (
        <span key={`u-parts-${i}`}>
          { parts[0] }
          <button
            type="button"
            onClick={ handleExpand }
            className="px-1 text-brand-accent hover:underline"
            title={ identifier ? 'Show all authors' : 'Identifier not found' }
            disabled={ !identifier }
          >
            ...
          </button>
          { parts.slice(1).join('...') }
        </span>
      )
    }
    return <span key={`u-child-${i}`}>{ child }</span>
  })

  return (
    <li { ...props }>
      { replaced }
    </li>
  )
}
