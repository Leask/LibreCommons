import { NextRequest, NextResponse } from 'next/server'

const API_BASE_URL = process.env.SEARCH_API_URL ?? 'http://localhost:8081'

async function proxyApiKeyRequest(request: NextRequest, init: RequestInit): Promise<NextResponse> {
  const targetUrl = `${API_BASE_URL}/api/v1/api-keys`

  try {
    const cookieHeader = request.headers.get('cookie') ?? undefined

    const backendResponse = await fetch(targetUrl, {
      ...init,
      headers: {
        accept: 'application/json',
        ...(cookieHeader ? { cookie: cookieHeader } : {}),
      },
      cache: 'no-store',
    })

    const body = await backendResponse.text()
    const response = new NextResponse(body, {
      status: backendResponse.status,
      headers: {
        'content-type': backendResponse.headers.get('content-type') ?? 'application/json',
      },
    })

    backendResponse.headers.forEach((value, key) => {
      if (key.toLowerCase() === 'set-cookie') {
        response.headers.append('set-cookie', value)
      }
    })

    return response
  } catch (error) {
    console.error('API key proxy error:', error)
    return NextResponse.json({ status: 'error', message: 'Unable to process API key request.' }, { status: 500 })
  }
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  return proxyApiKeyRequest(request, { method: 'GET' })
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  return proxyApiKeyRequest(request, { method: 'POST' })
}
