import { NextRequest, NextResponse } from 'next/server'

export async function POST(req: NextRequest) {
    try {
        const { message } = (await req.json()) as { message: string }
        if (!message?.trim()) {
            return NextResponse.json({ error: 'Message is required' }, { status: 400 })
        }

        const a2aBaseUrl = process.env.A2A_API_URL || 'http://localhost:8083'

        // Create JSONRPC request for a2a streaming
        const jsonrpcRequest = {
            jsonrpc: '2.0',
            method: 'message/send',
            params: {
                message: {
                    role: 'user',
                    parts: [{ kind: 'text', text: message }],
                    messageId: crypto.randomUUID(),
                }
            },
            id: crypto.randomUUID(),
        }

        // Call a2a JSONRPC endpoint
        const response = await fetch(`${a2aBaseUrl}/`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(jsonrpcRequest),
        })

        if (!response.ok) {
            const error = await response.json().catch(() => ({}))
            return NextResponse.json({ error: error.detail || 'A2A service error' }, { status: response.status })
        }

        // Return the JSON response directly
        const responseData = await response.json()
        return NextResponse.json(responseData)

    } catch (error) {
        console.error('A2A proxy error:', error)
        return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
    }
}
