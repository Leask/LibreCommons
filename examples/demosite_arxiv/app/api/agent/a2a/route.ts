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

        // Check if the response is streaming
        const contentType = response.headers.get('content-type')
        console.log('A2A Response Content-Type:', contentType)

        // For now, let's try to handle all responses as potential streaming
        // and let the frontend decide how to process them
        const stream = new ReadableStream({
            start(controller) {
                const reader = response.body?.getReader()
                if (!reader) {
                    controller.close()
                    return
                }

                const decoder = new TextDecoder()
                let buffer = ''

                const pump = async () => {
                    try {
                        while (true) {
                            const { done, value } = await reader.read()
                            if (done) {
                                // Process any remaining buffer
                                if (buffer.trim()) {
                                    try {
                                        const parsed = JSON.parse(buffer.trim())
                                        controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(parsed)}\n\n`))
                                    } catch {
                                        // If not JSON, send as text
                                        controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ text: buffer.trim() })}\n\n`))
                                    }
                                }
                                controller.close()
                                break
                            }

                            buffer += decoder.decode(value, { stream: true })
                            const lines = buffer.split('\n')
                            buffer = lines.pop() || '' // Keep incomplete line in buffer

                            for (const line of lines) {
                                const trimmedLine = line.trim()
                                if (!trimmedLine) continue

                                // Try to parse as JSON first
                                try {
                                    const parsed = JSON.parse(trimmedLine)
                                    // Send as Server-Sent Events format
                                    controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(parsed)}\n\n`))
                                } catch {
                                    // If not JSON, treat as plain text
                                    controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ text: trimmedLine })}\n\n`))
                                }
                            }
                        }
                    } catch (error) {
                        console.error('Streaming error:', error)
                        controller.error(error)
                    }
                }
                pump()
            }
        })

        return new Response(stream, {
            headers: {
                'Content-Type': 'text/event-stream',
                'Cache-Control': 'no-cache',
                'Connection': 'keep-alive',
            },
        })

    } catch (error) {
        console.error('A2A proxy error:', error)
        return NextResponse.json({ error: 'Internal server error' }, { status: 500 })
    }
}
