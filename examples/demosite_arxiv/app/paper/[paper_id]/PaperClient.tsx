"use client"

import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { CardContent } from '@/components/ui/card'
import { api } from '@/lib/api'

export default function PaperClient({ paper_id }: { paper_id: string }) {
  const [markdown, setMarkdown] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState<boolean>(true)

  useEffect(() => {
    async function run() {
      try {
        setLoading(true)
        setError(null)
        setMarkdown(null)

        const res = await api.arxiv.fetchMarkdownById(paper_id)
        if (!res.ok) throw new Error('Markdown not available')
        const data: { markdown?: string } = await res.json()
        setMarkdown(typeof data.markdown === 'string' ? data.markdown : '')
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Failed to load markdown')
      } finally {
        setLoading(false)
      }
    }

    run()
  }, [paper_id])

  if (loading) {
    return (
      <CardContent>
        <div className="text-muted-foreground">Loading markdown…</div>
      </CardContent>
    )
  }

  if (error) {
    return (
      <CardContent>
        <div className="text-muted-foreground text-sm">
          <p className="mb-2">Unable to load this markdown.</p>
          <p>Try using the origin or PDF links above.</p>
        </div>
      </CardContent>
    )
  }

  return (
    <CardContent>
      { markdown ? (
        <div className="prose prose-sm max-w-none text-foreground prose-p:text-foreground prose-headings:text-foreground prose-strong:text-foreground prose-code:text-foreground prose-pre:text-foreground prose-blockquote:text-foreground prose-a:text-primary hover:prose-a:text-primary/80 prose-ul:text-foreground prose-ol:text-foreground prose-li:text-foreground prose-ul:marker:text-foreground/70 prose-ol:marker:text-foreground/70">
          <ReactMarkdown>{ markdown || '' }</ReactMarkdown>
        </div>
      ) : (
        <div className="text-muted-foreground text-sm">
          <p className="mb-2">Markdown not available. Try the origin or PDF links above.</p>
        </div>
      ) }
    </CardContent>
  )
}
