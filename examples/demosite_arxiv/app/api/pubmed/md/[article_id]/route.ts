import { NextRequest, NextResponse } from 'next/server'

const MARKDOWN_ACCEPT_HEADER = 'text/markdown, text/plain, */*'

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ article_id: string }> }
) {
  const base = process.env.SEARCH_API_URL
  const { article_id } = await params
  const id = decodeURIComponent(article_id || '')

  if (!base || !id) {
    return new NextResponse('Missing configuration or article_id', { status: 400 })
  }

  const trimmedBase = base.endsWith('/') ? base.slice(0, -1) : base
  const upstreamPaths = [
    `${trimmedBase}/api/v1/pubmed/md/${encodeURIComponent(id)}`,
    `${trimmedBase}/api/v1/pubmed/markdown/${encodeURIComponent(id)}`,
  ]

  try {
    let lastStatus = 502

    for (const url of upstreamPaths) {
      const res = await fetch(url, {
        headers: { accept: MARKDOWN_ACCEPT_HEADER },
        next: { revalidate: 300 },
      })
      if (res.ok) {
        const text = await res.text()
        return new NextResponse(text, {
          status: 200,
          headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
        })
      }
      lastStatus = res.status
    }

    return new NextResponse('Failed to fetch markdown', { status: lastStatus })
  } catch (error) {
    console.error('PubMed markdown error:', error)
    return new NextResponse('Upstream error', { status: 502 })
  }
}
