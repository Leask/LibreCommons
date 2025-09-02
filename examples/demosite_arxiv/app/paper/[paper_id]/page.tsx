import React from 'react'
import Link from 'next/link'
import { Card, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import PaperClient from './PaperClient'

type PageProps = { params: Promise<{ paper_id: string }> }

export const dynamic = 'force-dynamic'

export async function generateMetadata({ params }: PageProps) {
  const { paper_id } = await params
  return { title: `Paper ${paper_id} | arXiv Search` }
}

export default async function PaperPage({ params }: PageProps) {
  const { paper_id } = await params

  return (
    <div className="min-h-screen bg-gradient-to-br from-pure-black via-dark-gray to-pure-black">
      <div className="container mx-auto px-4 py-10">
        <Card className="bg-card/80 backdrop-blur-xl border-border/50">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground">arXiv: {paper_id}</CardTitle>
            <div className="flex gap-2">
              <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                <a href={`https://arxiv.org/abs/${paper_id}`} target="_blank" rel="noopener noreferrer">Open Origin</a>
              </Button>
              <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                <a href={`https://arxiv.org/pdf/${paper_id}`} target="_blank" rel="noopener noreferrer">Open PDF</a>
              </Button>
              <Button asChild variant="ghost" size="sm" className="text-xs px-3 py-1 h-auto">
                <Link href="/">← Back to search</Link>
              </Button>
            </div>
          </CardHeader>
          <PaperClient paper_id={paper_id} />
        </Card>
      </div>
    </div>
  )
}
