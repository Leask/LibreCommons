import { NextRequest, NextResponse } from 'next/server'

const API_BASE_URL = process.env.SEARCH_API_URL ?? 'http://localhost:8081'

export async function GET(request: NextRequest): Promise<NextResponse> {
  const targetUrl = `${API_BASE_URL}/api/v1/login`

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

    const location = backendResponse.headers.get('location')

    if (!location) {
      const body = await backendResponse.text()
      const fallback = new NextResponse(body || 'Login redirect missing location header', {
        status: backendResponse.status,
        headers: {
          'content-type': backendResponse.headers.get('content-type') ?? 'text/plain',
        },
      })

      backendResponse.headers.forEach((value, key) => {
        if (key.toLowerCase() === 'set-cookie') {
          fallback.headers.append('set-cookie', value)
        }
      })

      return fallback
    }

    const redirectResponse = NextResponse.redirect(location, backendResponse.status)
    backendResponse.headers.forEach((value, key) => {
      if (key.toLowerCase() === 'set-cookie') {
        redirectResponse.headers.append('set-cookie', value)
      }
    })

    return redirectResponse
  } catch (error) {
    console.error('Login proxy error:', error)
    return NextResponse.json({ status: 'error', message: 'Unable to initiate login flow.' }, { status: 500 })
  }
}
