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
        <div className="text-muted-foreground dark:text-white/70">Loading markdown…</div>
      </CardContent>
    )
  }

  if (error) {
    return (
      <CardContent>
        <div className="text-muted-foreground dark:text-white/70 text-sm">
          <p className="mb-2">Unable to load this markdown.</p>
          <p>Try using the origin or PDF links above.</p>
        </div>
      </CardContent>
    )
  }

  return (
    <CardContent>
      { markdown ? (
        <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white prose-pre:text-foreground dark:prose-pre:text-white prose-blockquote:text-foreground dark:prose-blockquote:text-white prose-a:text-primary hover:prose-a:text-primary/80 prose-ul:text-foreground dark:prose-ul:text-white prose-ol:text-foreground dark:prose-ol:text-white prose-li:text-foreground dark:prose-li:text-white prose-ul:marker:text-foreground/70 prose-ol:marker:text-foreground/70">
          <ReactMarkdown>{ markdown || '' }</ReactMarkdown>
        </div>
      ) : (
        <div className="text-muted-foreground dark:text-white/70 text-sm">
          <p className="mb-2">Markdown not available. Try the origin or PDF links above.</p>
        </div>
      ) }
    </CardContent>
  )
}
