import { NextRequest, NextResponse } from 'next/server'

const API_BASE_URL = process.env.SEARCH_API_URL ?? 'http://localhost:8081'

export async function GET(request: NextRequest): Promise<NextResponse> {
  const incomingUrl = new URL(request.url)
  const targetUrl = new URL(`${API_BASE_URL}/api/v1/callback`)
  targetUrl.search = incomingUrl.search

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

    const redirectTarget = new URL('/', incomingUrl.origin)
    if (backendResponse.ok) {
      redirectTarget.searchParams.set('auth', 'success')
    } else {
      redirectTarget.searchParams.set('auth_error', '1')
      const errorBody = await backendResponse.text()
      console.error('OAuth callback error:', backendResponse.status, errorBody)
    }

    const response = NextResponse.redirect(redirectTarget.toString(), backendResponse.ok ? 302 : 303)
    backendResponse.headers.forEach((value, key) => {
      if (key.toLowerCase() === 'set-cookie') {
        response.headers.append('set-cookie', value)
      }
    })

    return response
  } catch (error) {
    console.error('OAuth callback proxy error:', error)
    const failureRedirect = new URL('/', incomingUrl.origin)
    failureRedirect.searchParams.set('auth_error', '1')
    return NextResponse.redirect(failureRedirect.toString(), 303)
  }
}
