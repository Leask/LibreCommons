import { NextRequest, NextResponse } from 'next/server'

export async function POST(request: NextRequest) {
  try {
    const body = await request.json()
    const { query, options, max_results = 20 } = body || {}
    const base = process.env.SEARCH_API_URL

    if (!base || !query) {
      return NextResponse.json(
        { error: 'Missing configuration or query' },
        { status: 400 }
      )
    }

    const res = await fetch(`${base}/api/v1/pubmed/query`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        accept: 'application/json',
      },
      body: JSON.stringify({
        query,
        options,
        max_results,
      }),
    })

    if (!res.ok) {
      let detail: unknown = null
      try {
        detail = await res.json()
      } catch {
        detail = await res.text().catch(() => null)
      }

      const message =
        (detail &&
          typeof detail === 'object' &&
          'detail' in detail &&
          typeof (detail as { detail?: unknown }).detail === 'string'
          ? (detail as { detail: string }).detail
          : null) || 'Search service error'

      return NextResponse.json({ error: message }, { status: res.status })
    }

    const data = await res.json()
    return NextResponse.json(data)
  } catch (error) {
    console.error('PubMed search error:', error)
    return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
  }
}
