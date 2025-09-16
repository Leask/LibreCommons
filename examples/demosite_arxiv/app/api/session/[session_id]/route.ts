// Use Web standard Request/Response types in Route Handlers

export async function GET(request: Request): Promise<Response> {
  try {
    const a2aBaseUrl = process.env.SEARCH_API_URL || 'http://localhost:8081'
    const url = new URL(request.url)
    const match = url.pathname.match(/\/api\/session\/([^/]+)$/)
    const sessionId = match?.[1] || ''
    const target = `${a2aBaseUrl}/api/v1/session/${encodeURIComponent(sessionId)}${url.search}`

    const resp = await fetch(target, { method: 'GET' })
    const contentType = resp.headers.get('Content-Type') || 'application/json'
    const body = await resp.text()

    return new Response(body, { status: resp.status, headers: { 'Content-Type': contentType } })
  } catch (e) {
    console.error('Proxy /api/v1/session error:', e)
    return new Response(JSON.stringify({ error: 'Internal server error' }), { status: 500, headers: { 'Content-Type': 'application/json' } })
  }
}
