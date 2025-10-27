import React from 'react'
import Link from 'next/link'
import { Card, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import PaperClient from '../[paper_id]/PaperClient'

type PageProps = { params: Promise<{ paper_id: string[] }> }

export const dynamic = 'force-dynamic'

export async function generateMetadata({ params }: PageProps) {
  const { paper_id } = await params
  const id = Array.isArray(paper_id) ? paper_id.join('/') : String(paper_id)
  return { title: `Paper ${id}` }
}

export default async function PaperPage({ params }: PageProps) {
  const { paper_id } = await params
  const id = Array.isArray(paper_id) ? paper_id.join('/') : String(paper_id)

  return (
    <div className="min-h-screen bg-gradient-to-br from-pure-black via-dark-gray to-pure-black">
      <div className="container mx-auto px-4 py-10">
        <Card className="bg-card/80 backdrop-blur-xl border-border/50 text-foreground dark:text-white">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground dark:text-white">arXiv: { id }</CardTitle>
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
          <PaperClient paper_id={ id } />
        </Card>
      </div>
    </div>
  )
}
