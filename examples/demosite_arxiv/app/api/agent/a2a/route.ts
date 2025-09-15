import { NextRequest, NextResponse } from 'next/server'

export async function POST(req: NextRequest) {
    try {
        const a2aBaseUrl = process.env.A2A_API_URL || 'http://localhost:8083'
        const incomingContentType = req.headers.get('content-type') || 'application/json'
        const rawBody = await req.text()

        // Transparent proxy: forward body as-is to A2A server
        const response = await fetch(`${a2aBaseUrl}/`, {
            method: 'POST',
            headers: { 'Content-Type': incomingContentType },
            body: rawBody,
        })

        if (!response.ok) {
            const error = await response.json().catch(() => ({}))
            return NextResponse.json({ error: error.detail || 'A2A service error' }, { status: response.status })
        }

        // Return response as-is (status, headers, body)
        const resHeaders = new Headers(response.headers)
        return new Response(response.body, { status: response.status, headers: resHeaders })

    } catch (error) {
        console.error('A2A proxy error:', error)
        return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
    }
}
