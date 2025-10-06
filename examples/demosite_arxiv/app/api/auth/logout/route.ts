import { NextRequest, NextResponse } from 'next/server'

const API_BASE_URL = process.env.SEARCH_API_URL ?? 'http://localhost:8081'

export async function POST(request: NextRequest): Promise<NextResponse> {
  const targetUrl = `${API_BASE_URL}/api/v1/logout`

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'POST',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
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
    console.error('Logout proxy error:', error)
    return NextResponse.json({ status: 'error', message: 'Unable to sign out at this time.' }, { status: 500 })
  }
}
