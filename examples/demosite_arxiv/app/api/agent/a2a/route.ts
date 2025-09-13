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
                },
                configuration: {
                    accepted_output_modes: ['text/stream', 'application/stream', 'text/plain+stream']
                },
                metadata: {
                    streaming: true
                }
            },
            id: crypto.randomUUID(),
        }

        // Call a2a JSONRPC endpoint
        const response = await fetch(`${a2aBaseUrl}/`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'Accept': 'text/event-stream, application/stream, text/plain+stream',
                'Cache-Control': 'no-cache',
            },
            body: JSON.stringify(jsonrpcRequest),
        })

        if (!response.ok) {
            const error = await response.json().catch(() => ({}))
            return NextResponse.json({ error: error.detail || 'A2A service error' }, { status: response.status })
        }

        // Handle all responses as streaming since we've configured the request for streaming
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

                                    // Check if this is an A2A streaming response
                                    if (Array.isArray(parsed) && parsed.length > 0 && parsed[0].text !== undefined) {
                                        // This is a streaming chunk from A2A
                                        const chunk = parsed[0]
                                        const response = {
                                            result: {
                                                parts: [{
                                                    kind: 'text',
                                                    text: chunk.text
                                                }]
                                            }
                                        }
                                        controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(response)}\n\n`))
                                    } else {
                                        // Regular JSON response
                                        controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(parsed)}\n\n`))
                                    }
                                } catch {
                                    // If not JSON, treat as plain text
                                    const response = {
                                        result: {
                                            parts: [{
                                                kind: 'text',
                                                text: trimmedLine
                                            }]
                                        }
                                    }
                                    controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(response)}\n\n`))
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
