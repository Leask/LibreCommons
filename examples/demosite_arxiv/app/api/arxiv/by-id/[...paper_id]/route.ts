import { NextRequest, NextResponse } from 'next/server'

function normalizeId(id: string) {
  return id.replace(/v\d+$/i, '')
}

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ paper_id: string[] }> }
) {
  const base = process.env.SEARCH_API_URL
  const { paper_id: rawIds } = await params
  const id = Array.isArray(rawIds)
    ? rawIds.map((s) => decodeURIComponent(s)).join('/')
    : decodeURIComponent(String(rawIds))

  if (!base || !id) {
    return NextResponse.json({ error: 'Missing configuration or id' }, { status: 400 })
  }

  try {
    // 1) Try upstream meta endpoint for exact ID
    const res = await fetch(`${base}/api/v1/arxiv/meta/${encodeURIComponent(id)}`, {
      headers: { accept: 'application/json' },
    })
    if (res.ok) {
      const data = await res.json()
      const paper = (data as { paper?: unknown })?.paper || null
      if (paper) {
        return NextResponse.json({ paper })
      }
    }

    // 2) Fallback to search endpoint with ID query and conservative options
    const tryBodies = [
      { query: id, options: { refine_query: false, rerank: false, vector_weight: 0, bm25_weight: 1 }, max_results: 10 },
      { query: id, options: { search_type: 'all' }, max_results: 25 },
    ] as Array<{ query: string; options: Record<string, unknown>; max_results: number }>

    for (const body of tryBodies) {
      const sres = await fetch(`${base}/api/v1/arxiv/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', accept: 'application/json' },
        body: JSON.stringify(body),
      })
      if (!sres.ok) continue
      const sdata = await sres.json().catch(() => null)
      const papers: Array<{ paper_id?: string }> = sdata?.papers || []
      if (!papers.length) continue
      const exact = papers.find((p) => p?.paper_id === id)
      const byNorm = papers.find((p) => normalizeId(p?.paper_id || '') === normalizeId(id))
      const match = exact || byNorm
      if (match) {
        return NextResponse.json({ paper: match })
      }
    }

    // 3) Final fallback: fetch basic metadata from arXiv export API
    try {
      const exportRes = await fetch(`https://export.arxiv.org/api/query?id_list=${encodeURIComponent(id)}`, {
        headers: { accept: 'application/atom+xml,text/xml,*/*' },
      })
      if (exportRes.ok) {
        const xml = await exportRes.text()
        const titleMatch = xml.match(/<title>([\s\S]*?)<\/title>/)
        const summaryMatch = xml.match(/<summary>([\s\S]*?)<\/summary>/)
        // The first <title> is feed title; the second is entry title
        const titles = xml.match(/<title>([\s\S]*?)<\/title>/g) || []
        const entryTitle = titles.length >= 2 ? titles[1].replace(/<\/?title>/g, '') : (titleMatch?.[1] || '')
        const abstract = (summaryMatch?.[1] || '').trim()
        if (entryTitle) {
          return NextResponse.json({ paper: { paper_id: id, title: entryTitle.trim(), abstract } })
        }
      }
    } catch {}

    // Not found across strategies
    return NextResponse.json({ error: 'Not found' }, { status: 404 })
  } catch {
    return NextResponse.json({ error: 'Upstream error' }, { status: 502 })
  }
}
