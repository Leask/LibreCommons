import { NextRequest, NextResponse } from 'next/server'

function normalizeId(id: string) {
  return id.replace(/v\d+$/i, '')
}

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ paper_id: string }> }
) {
  const base = process.env.SEARCH_API_URL
  const { paper_id: rawId } = await params
  const id = decodeURIComponent(rawId)

  if (!base || !id) {
    return NextResponse.json({ error: 'Missing configuration or id' }, { status: 400 })
  }

  try {
    // Use upstream meta endpoint to get a single paper by exact ID
    const res = await fetch(`${base}/api/v1/arxiv/meta/${encodeURIComponent(id)}`, {
      headers: { accept: 'application/json' },
    })
    if (res.status === 404) {
      return NextResponse.json({ error: 'Not found' }, { status: 404 })
    }
    if (!res.ok) {
      return NextResponse.json({ error: 'Upstream error' }, { status: 502 })
    }
    const data = await res.json()
    const paper = (data as any)?.paper || null
    if (!paper) {
      return NextResponse.json({ error: 'Not found' }, { status: 404 })
    }
    return NextResponse.json({ paper })
  } catch (e) {
    return NextResponse.json({ error: 'Upstream error' }, { status: 502 })
  }
}
