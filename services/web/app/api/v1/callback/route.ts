import { NextRequest, NextResponse } from 'next/server'
import { api } from '@/lib/api'

export async function GET(request: NextRequest): Promise<NextResponse> {
  const incomingUrl = new URL(request.url)
  const apiBaseUrl = (process.env.SEARCH_API_URL ?? 'http://localhost:8081').trim()
  const publicBase = (process.env.NEXT_PUBLIC_BASE_URL ?? '').trim()
  const targetUrl = new URL(api.auth.callback(), apiBaseUrl)
  targetUrl.search = incomingUrl.search

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

    const xfProto = request.headers.get('x-forwarded-proto') || ''
    const xfHost = request.headers.get('x-forwarded-host') || request.headers.get('host') || ''
    const forwardedOrigin = xfHost ? `${(xfProto || 'http')}://${xfHost}` : ''
    const origin = publicBase || forwardedOrigin || new URL(request.url).origin
    const redirectTarget = new URL('/', origin)
    if (!backendResponse.ok) {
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
    return NextResponse.redirect(failureRedirect.toString(), 303)
  }
}