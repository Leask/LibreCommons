"use client"

import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { CardContent } from '@/components/ui/card'

type Paper = {
  paper_id: string
  title: string
  hash?: string
  authors?: string[]
  abstract?: string
}

// function normalizeId(id: string) {
//   return id.replace(/v\d+$/i, '')
// }

export default function PaperClient({ paper_id }: { paper_id: string }) {
  const [paper, setPaper] = useState<Paper | null>(null)
  const [markdown, setMarkdown] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState<boolean>(true)

  useEffect(() => {
    let cancelled = false

    async function run() {
      try {
        setLoading(true)
        setError(null)
        setPaper(null)
        setMarkdown(null)

        // Use internal ID resolver API for robust matching
        const res = await fetch(`/api/arxiv/by-id/${paper_id.split('/').map(encodeURIComponent).join('/')}`)
        if (!res.ok) throw new Error('Paper not found by ID')
        const data = await res.json()
        const chosen: Paper | null = data?.paper || null
        if (!chosen) throw new Error('Paper not found by ID')

        if (cancelled) return
        setPaper(chosen)

        if (chosen.hash) {
          const mdRes = await fetch(`/api/arxiv/md/${chosen.hash}`)
          if (mdRes.ok) {
            const text = await mdRes.text()
            if (!cancelled) setMarkdown(text)
          }
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Failed to load paper')
      } finally {
        if (!cancelled) setLoading(false)
      }
    }

    run()
    return () => {
      cancelled = true
    }
  }, [paper_id])

  if (loading) {
    return (
      <CardContent>
        <div className="text-muted-foreground">Loading paper…</div>
      </CardContent>
    )
  }

  if (error && !paper) {
    return (
      <CardContent>
        <div className="text-muted-foreground text-sm">
          <p className="mb-2">Unable to resolve this paper by ID.</p>
          <p>Try the origin or PDF links above.</p>
        </div>
      </CardContent>
    )
  }

  return (
    <CardContent>
      { paper?.title && (
        <h2 className="text-xl font-semibold mb-4 text-foreground">{ paper.title }</h2>
      ) }
      { markdown ? (
        <div className="prose prose-sm max-w-none text-foreground prose-p:text-foreground prose-headings:text-foreground prose-strong:text-foreground prose-code:text-foreground prose-pre:text-foreground prose-blockquote:text-foreground prose-a:text-primary hover:prose-a:text-primary/80 prose-ul:text-foreground prose-ol:text-foreground prose-li:text-foreground prose-ul:marker:text-foreground/70 prose-ol:marker:text-foreground/70">
          <ReactMarkdown>{ markdown || '' }</ReactMarkdown>
        </div>
      ) : (
        <div className="text-muted-foreground text-sm">
          <p className="mb-2">Markdown not available. Try the origin or PDF links above.</p>
          { paper?.abstract && (
            <div className="prose prose-sm max-w-none"><p>{ paper.abstract || '' }</p></div>
          ) }
        </div>
      ) }
    </CardContent>
  )
}
