import { NextRequest, NextResponse } from 'next/server'
import { feedCache } from '@/lib/cache'

type FeedType = 'most' | 'top'
type WindowType = 'day' | '3d' | 'week' | 'month'

function computeWindowRange(win: WindowType) {
  const now = new Date()
  const end = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()))
  const start = new Date(end)
  const delta = win === 'day' ? 1 : win === '3d' ? 3 : win === 'week' ? 7 : 30
  start.setUTCDate(start.getUTCDate() - delta)
  // Convert to YYYYMM and provide coarse range for backend; we will filter client-side additionally if needed.
  const yyyymm = (d: Date) => d.getUTCFullYear() * 100 + (d.getUTCMonth() + 1)
  return { startMonth: yyyymm(start), endMonth: yyyymm(end), start, end }
}

function sortPapers(feed: FeedType, papers: any[]) {
  const byNum = (v: unknown) => (typeof v === 'number' ? v : Number(v) || 0)
  if (feed === 'most') {
    return papers.slice().sort((a, b) => {
      const bd = byNum(b.pub_date_year_month)
      const ad = byNum(a.pub_date_year_month)
      if (bd !== ad) return bd - ad
      const bc = byNum(b.citation_count)
      const ac = byNum(a.citation_count)
      if (bc !== ac) return bc - ac
      const br = byNum(b.rank_score)
      const ar = byNum(a.rank_score)
      return br - ar
    })
  }
  // top recent
  return papers.slice().sort((a, b) => {
    const br = byNum(b.rank_score)
    const ar = byNum(a.rank_score)
    if (br !== ar) return br - ar
    const bc = byNum(b.citation_count)
    const ac = byNum(a.citation_count)
    if (bc !== ac) return bc - ac
    const bd = byNum(b.pub_date_year_month)
    const ad = byNum(a.pub_date_year_month)
    return bd - ad
  })
}

export async function POST(req: NextRequest) {
  const base = process.env.SEARCH_API_URL
  if (!base) return NextResponse.json({ error: 'Missing SEARCH_API_URL' }, { status: 500 })

  const body = await req.json().catch(() => ({})) as {
    feed?: FeedType
    window?: WindowType
    categories?: string[]
    offset?: number
    limit?: number
  }

  const feed: FeedType = (body.feed === 'top' ? 'top' : 'most')
  const win: WindowType = (['day','3d','week','month'] as WindowType[]).includes(body.window as WindowType) ? (body.window as WindowType) : 'week'
  const categories = Array.isArray(body.categories) ? body.categories.filter(Boolean) : []
  const offset = Number.isFinite(body.offset) ? Math.max(0, Number(body.offset)) : 0
  const limit = Number.isFinite(body.limit) ? Math.min(50, Math.max(10, Number(body.limit))) : 20

  const { startMonth, endMonth } = computeWindowRange(win)

  // Build a canonical cache key independent of offset/limit (cache full list for the window)
  const cacheKey = JSON.stringify({ v: 1, feed, win, categories })
  const ttlMs = win === 'day' ? 60_000 : win === '3d' ? 120_000 : win === 'week' ? 180_000 : 300_000

  let all: any[] | null = feedCache.get(cacheKey)
  if (!all) {
    // Fetch enough to cover common pagination; ask for up to 200 to keep it snappy but bounded
    const max_results = 200
    const res = await fetch(`${base}/api/v1/arxiv/query`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', accept: 'application/json' },
      body: JSON.stringify({
        query: '*',
        options: {
          search_type: 'all',
          date_range_start: String(startMonth),
          date_range_end: String(endMonth),
          categories: categories.length ? categories : undefined,
        },
        max_results,
      }),
      // A short timeout via AbortController would be nice; Next fetch lacks per-request timeout
    })
    if (!res.ok) {
      const err = await res.json().catch(() => ({}))
      return NextResponse.json({ error: err.detail || 'Upstream search error' }, { status: 502 })
    }
    const data = await res.json().catch(() => ({}))
    const papers: any[] = Array.isArray(data?.papers) ? data.papers : []
    all = sortPapers(feed, papers)
    feedCache.set(cacheKey, all, ttlMs)
  }

  const page = all.slice(offset, offset + limit)
  const nextOffset = offset + page.length < all.length ? offset + page.length : null
  return NextResponse.json({ papers: page, total: all.length, nextOffset })
}

