import { NextRequest, NextResponse } from 'next/server'

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ hash: string }> }
) {
  const base = process.env.SEARCH_API_URL
  const { hash } = await params
  if (!base || !hash) {
    return new NextResponse('Missing configuration or hash', { status: 400 })
  }
  try {
    const res = await fetch(`${base}/api/v1/arxiv/md/${hash}`, {
      headers: { accept: 'text/markdown, text/plain, */*' },
      // Ensure this proxy is not statically cached forever
      next: { revalidate: 300 },
    })
    if (!res.ok) {
      return new NextResponse('Failed to fetch markdown', { status: res.status })
    }
    const text = await res.text()
    return new NextResponse(text, {
      status: 200,
      headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
    })
  } catch (e) {
    return new NextResponse('Upstream error', { status: 502 })
  }
}
