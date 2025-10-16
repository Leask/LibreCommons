import { NextRequest, NextResponse } from 'next/server'
import { api } from '@/lib/api'

/**
 * OAuth callback handler that proxies the authentication response from the OAuth provider
 * to the backend API, and handles the redirect back to the frontend.
 * 
 * The flow:
 * 1. OAuth provider redirects to this endpoint with auth code
 * 2. This handler forwards the request to the backend API (handled by Caddy)
 * 3. Backend processes the auth code and sets cookies
 * 4. This handler copies the cookies and redirects to the frontend
 */
export async function GET(request: NextRequest): Promise<NextResponse> {
  const incomingUrl = new URL(request.url)
  
  // Construct API URL - Caddy will handle the routing
  const targetUrl = new URL(api.auth.callback, incomingUrl.origin)
  targetUrl.search = incomingUrl.search

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

    // Always redirect back to homepage
    // Get the actual host and protocol from forwarded headers
    const host = request.headers.get('x-forwarded-host') ?? request.headers.get('host')
    const proto = request.headers.get('x-forwarded-proto') ?? 'http'
    const redirectTarget = new URL('/', `${proto}://${host}`)
    console.log('Redirecting to:', redirectTarget.toString());
    
    if (!backendResponse.ok) {
      const errorBody = await backendResponse.text()
      console.error('OAuth callback error:', backendResponse.status, errorBody)
    }

    // Use 302 for successful auth, 303 for failures
    const response = NextResponse.redirect(redirectTarget.toString(), backendResponse.ok ? 302 : 303)
    
    // Copy any cookies set by the backend
    backendResponse.headers.forEach((value, key) => {
      if (key.toLowerCase() === 'set-cookie') {
        response.headers.append('set-cookie', value)
      }
    })

    return response
  } catch (error) {
    console.error('OAuth callback proxy error:', error)
    const host = request.headers.get('x-forwarded-host') ?? request.headers.get('host')
    const proto = request.headers.get('x-forwarded-proto') ?? 'http'
    const failureRedirect = new URL('/', `${proto}://${host}`)
    return NextResponse.redirect(failureRedirect.toString(), 303)
  }
}
