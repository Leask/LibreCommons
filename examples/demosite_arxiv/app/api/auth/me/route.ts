import { NextRequest, NextResponse } from 'next/server'

const API_BASE_URL = process.env.SEARCH_API_URL ?? 'http://localhost:8081'

export async function GET(request: NextRequest): Promise<NextResponse> {
  const targetUrl = `${API_BASE_URL}/api/v1/me`

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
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
    console.error('Auth me proxy error:', error)
    return NextResponse.json({ status: 'error', message: 'Unable to determine authentication state.' }, { status: 500 })
  }
}
