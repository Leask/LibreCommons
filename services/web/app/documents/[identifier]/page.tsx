import React from 'react'
import Link from 'next/link'
import ReactMarkdown from 'react-markdown'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

type PageProps = { params: Promise<{ identifier: string }> }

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

  try {
    const res = await api.markdown.fetchByIdentifier(decoded)
    if (!res.ok) {
      error = `Markdown not available (${res.status})`
    } else {
      const raw = await res.text().catch(() => '')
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

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <Card className="theme-doc-card">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground">
              { source }: { decoded }
            </CardTitle>
            <div className="flex gap-2">
              <Button asChild variant="ghost" size="sm" className="text-xs px-3 py-1 h-auto">
                <Link href="/">← Back to search</Link>
              </Button>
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
