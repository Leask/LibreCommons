import React from 'react'
import Link from 'next/link'
import ReactMarkdown from 'react-markdown'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

type PageProps = { params: Promise<{ identifier: string }> }
type PaperMeta = {
  paper?: {
    title?: string
    authors?: string[]
    journal?: string
    doi?: string
    categories?: string[]
    pub_date?: string
    url_source?: string
    url_markdown?: string
  }
}

export const dynamic = 'force-dynamic'

const parseIdentifier = (raw: string) => {
  const decoded = decodeURIComponent(raw)
  const [source, idType, value] = decoded.split(':')
  return {
    decoded,
    source: source || 'document',
    idType: idType || '',
    value: value || decoded,
  }
}

/**
 * Generate metadata for the document page.
 */
export async function generateMetadata({ params }: PageProps) {
  const { identifier } = await params
  const { decoded, source } = parseIdentifier(identifier)
  // Attempt to hydrate title from meta for better SEO/snippets
  try {
    const res = await api.meta.fetchByIdentifier(decoded)
    if (res.ok) {
      const meta = await res.json().catch(() => null) as PaperMeta | null
      const paperTitle = meta?.paper?.title
      if (paperTitle && paperTitle.trim()) {
        return { title: paperTitle.trim() }
      }
    }
  } catch { /* ignore */ }
  return { title: `${source} ${decoded}` }
}

/**
 * Server-side rendered document page.
 * Fetches markdown on the server using the unified identifier so search engines can index content.
 */
export default async function DocumentPage({ params }: PageProps) {
  const { identifier } = await params
  const { decoded, source } = parseIdentifier(identifier)

  let markdown = ''
  let error: string | null = null
  let meta: PaperMeta | null = null

  try {
    const [metaRes, mdRes] = await Promise.all([
      api.meta.fetchByIdentifier(decoded),
      api.markdown.fetchByIdentifier(decoded),
    ])

    if (metaRes.ok) {
      meta = await metaRes.json().catch(() => null)
    }

    if (!mdRes.ok) {
      error = `Markdown not available (${mdRes.status})`
    } else {
      const raw = await mdRes.text().catch(() => '')
      if (raw) {
        try {
          const payload = JSON.parse(raw) as { markdown?: string }
          markdown = typeof payload.markdown === 'string' ? payload.markdown : raw
        } catch {
          markdown = raw
        }
      }
    }
  } catch (e) {
    console.error('Error fetching markdown:', e)
    error = e instanceof Error ? e.message : 'Failed to load markdown'
  }

  const paper = meta?.paper || {}
  const title = paper.title || `${source}: ${decoded}`
  const authors = Array.isArray(paper.authors) ? paper.authors : []
  const categories = Array.isArray(paper.categories) ? paper.categories : []
  const journal = paper.journal
  const doi = paper.doi
  const pubDate = paper.pub_date
  const sourceUrl = paper.url_source
  const markdownUrl = paper.url_markdown

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <Card className="theme-doc-card">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground break-words">{ title }</CardTitle>
            <div className="flex gap-2">
              { sourceUrl ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ sourceUrl } target="_blank" rel="noopener noreferrer">Open Source</a>
                </Button>
              ) : null }
              { markdownUrl ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ markdownUrl } target="_blank" rel="noopener noreferrer">Download Markdown</a>
                </Button>
              ) : null }
              { doi ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ `https://doi.org/${doi}` } target="_blank" rel="noopener noreferrer">DOI</a>
                </Button>
              ) : null }
              <Button asChild variant="ghost" size="sm" className="text-xs px-3 py-1 h-auto">
                <Link href="/">← Back to search</Link>
              </Button>
            </div>
            <div className="space-y-1 text-sm text-muted-foreground">
              <div className="flex flex-wrap gap-2">
                <span className="font-semibold text-foreground">ID:</span>
                <span className="break-all">{ decoded }</span>
              </div>
              { authors.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Authors:</span>
                  <span className="break-words">{ authors.join(', ') }</span>
                </div>
              ) }
              { journal && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Journal:</span>
                  <span className="break-words">{ journal }</span>
                </div>
              ) }
              { pubDate && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Publish Date:</span>
                  <span>{ pubDate }</span>
                </div>
              ) }
              { categories.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Categories:</span>
                  <span className="break-words">{ categories.join(', ') }</span>
                </div>
              ) }
            </div>
          </CardHeader>
          <CardContent>
            { error ? (
              <div className="text-muted-foreground dark:text-white/70 text-sm">
                <p className="mb-2">Unable to load this markdown.</p>
                <p className="break-words">Reason: { error }</p>
              </div>
            ) : (
              markdown ? (
                <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white">
                  <ReactMarkdown>{ markdown }</ReactMarkdown>
                </div>
              ) : (
                <div className="text-muted-foreground dark:text-white/70 text-sm">
                  <p className="mb-2">Markdown not available.</p>
                  <p className="break-words">Identifier: { decoded }</p>
                </div>
              )
            ) }
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
