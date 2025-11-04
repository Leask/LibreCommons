import React from 'react'
import Link from 'next/link'
import ReactMarkdown from 'react-markdown'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

type PageProps = { params: Promise<{ paper_id: string[] }> }

export const dynamic = 'force-dynamic'

/**
 * Generate metadata for the paper page.
 * Ensures page has a descriptive title for SEO.
 */
export async function generateMetadata({ params }: PageProps) {
  const { paper_id } = await params
  const id = Array.isArray(paper_id) ? paper_id.join('/') : String(paper_id)
  return { title: `Paper ${id}` }
}

/**
 * Server-side rendered paper page.
 * Fetches markdown on the server so search engines can index content
 * while preserving existing layout and styling.
 */
export default async function PaperPage({ params }: PageProps) {
  const { paper_id } = await params
  const id = Array.isArray(paper_id) ? paper_id.join('/') : String(paper_id)

  // Server-side fetch of markdown to ensure content is present in HTML
  let markdown: string = ''
  let error: string | null = null
  console.log('id', id)
  try {
    const res = await api.arxiv.fetchMarkdownById(id)
    console.log('res', res)
    if (!res.ok) {
      error = 'Markdown not available'
    } else {
      // Prefer plain text; gracefully handle JSON payloads that wrap markdown
      const raw = await res.text().catch(() => '')
      if (!raw) {
        markdown = ''
      } else {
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

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <Card className="theme-doc-card">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground">arXiv: { id }</CardTitle>
            <div className="flex gap-2">
              <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                <a href={ `https://arxiv.org/abs/${id}` } target="_blank" rel="noopener noreferrer">Open Origin</a>
              </Button>
              <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                <a href={ `https://arxiv.org/pdf/${id}` } target="_blank" rel="noopener noreferrer">Open PDF</a>
              </Button>
              <Button asChild variant="ghost" size="sm" className="text-xs px-3 py-1 h-auto">
                <Link href="/">← Back to search</Link>
              </Button>
            </div>
          </CardHeader>
          <CardContent>
            { error ? (
              <div className="text-muted-foreground dark:text-white/70 text-sm">
                <p className="mb-2">Unable to load this markdown.</p>
                <p>Try using the origin or PDF links above.</p>
              </div>
            ) : (
              markdown ? (
                <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white">
                  <ReactMarkdown>{ markdown }</ReactMarkdown>
                </div>
              ) : (
                <div className="text-muted-foreground dark:text-white/70 text-sm">
                  <p className="mb-2">Markdown not available. Try the origin or PDF links above.</p>
                </div>
              )
            ) }
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
