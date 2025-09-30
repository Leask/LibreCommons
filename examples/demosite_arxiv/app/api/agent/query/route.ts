import { NextRequest, NextResponse } from 'next/server'

type Message = { role: 'user' | 'assistant' | 'system'; content: string }

export async function POST(req: NextRequest) {
  try {
    const { messages } = (await req.json()) as { messages: Message[] }
    const last = messages?.slice().reverse().find(m => m.role === 'user')
    const query = last?.content?.trim()
    if (!query) {
      return NextResponse.json({ error: 'Empty query' }, { status: 400 })
    }

    const body = {
      query,
      max_results: 10,
      options: {},
    }

    const base = process.env.SEARCH_API_URL
    if (!base) {
      return NextResponse.json({ error: 'SEARCH_API_URL is not configured' }, { status: 500 })
    }

    const resp = await fetch(`${base}/api/v1/arxiv/query`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', accept: 'application/json', 'x-real-client-ip': req.headers.get('x-forwarded-for') || req.ip },
      body: JSON.stringify(body),
    })
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}))
      return NextResponse.json({ error: err.detail || 'Upstream error' }, { status: resp.status })
    }
    const data = await resp.json()

    const papers: Array<{
      title: string
      url: string
      paper_id?: string
      abstract?: string
      categories?: string[]
      citation_count?: number
    }> = data?.papers || data?.results || []

    if (!Array.isArray(papers) || papers.length === 0) {
      return NextResponse.json({ reply: 'No relevant results found.' })
    }

    const top = papers.slice(0, 5)
    const lines = top.map((p, i) => {
      const idPart = p.paper_id ? ` (arXiv:${p.paper_id})` : ''
      const cat = Array.isArray(p.categories) && p.categories.length ? ` — ${p.categories.slice(0, 3).join(', ')}` : ''
      const cite = typeof p.citation_count === 'number' ? ` — citations: ${p.citation_count}` : ''
      return `${i + 1}. ${p.title}${idPart}${cat}${cite}\n${p.url || ''}`.trim()
    })
    const reply = `Here are some results for your query:\n\n${lines.join('\n\n')}\n\nYou can open details with the links above, or refine your question.`

    return NextResponse.json({ reply })
  } catch (e) {
    console.error('Agent query error:', e)
    return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
  }
}


