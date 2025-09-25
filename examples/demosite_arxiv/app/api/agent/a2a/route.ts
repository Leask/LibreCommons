import { NextRequest, NextResponse } from 'next/server'
import { PassThrough } from 'stream'

export const runtime = 'nodejs'
export const dynamic = 'force-dynamic'
export const fetchCache = 'force-no-store'

export async function POST(req: NextRequest) {
    try {
        const a2aBaseUrl = process.env.A2A_API_URL || 'http://localhost:8083'
        const incomingContentType = req.headers.get('content-type') || 'application/json'
        const acceptHeader = req.headers.get('accept') || 'application/json'
        const rawBody = await req.text()

        // Transparent proxy: forward body as-is to A2A server
        const response = await fetch(`${a2aBaseUrl}/`, {
            method: 'POST',
            headers: {
                'Content-Type': incomingContentType,
                'Accept': acceptHeader,
            },
            cache: 'no-store',
            body: rawBody,
        })

        if (!response.ok) {
            const error = await response.json().catch(() => ({}))
            return NextResponse.json({ error: error.detail || 'A2A service error' }, { status: response.status })
        }

        // Return response as-is (status, headers, body)
        if (!response.body) {
            return new Response(null, { status: response.status, headers: response.headers })
        }

        const resHeaders = new Headers(response.headers)
        resHeaders.delete('content-length')
        resHeaders.delete('Content-Length')
        resHeaders.delete('content-encoding')
        resHeaders.delete('Content-Encoding')
        resHeaders.set('Cache-Control', 'no-cache, no-transform')
        resHeaders.set('Connection', 'keep-alive')
        resHeaders.set('X-Accel-Buffering', 'no')

        const upstream = response.body
        const debugStream = process.env.A2A_STREAM_DEBUG?.toLowerCase() === 'true'
        const passThrough = new PassThrough()
        const reader = upstream.getReader()

        const forward = async () => {
            try {
                let chunkIndex = 0
                while (true) {
                    const { done, value } = await reader.read()
                    if (done) break
                    if (value) {
                        const bufferChunk = Buffer.from(value)
                        passThrough.write(bufferChunk)
                        if (debugStream) {
                            console.log(
                                `[A2A proxy] forwarded chunk #${++chunkIndex} (${bufferChunk.length} bytes)`
                            )
                        }
                    }
                }
                passThrough.end()
            } catch (err) {
                console.error('A2A stream proxy error:', err)
                passThrough.destroy(err as Error)
            }
        }

        forward()

        return new Response(passThrough as unknown as BodyInit, { status: response.status, headers: resHeaders })

    } catch (error) {
        console.error('A2A proxy error:', error)
        return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
    }
}
