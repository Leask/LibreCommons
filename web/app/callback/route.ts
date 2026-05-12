import { NextRequest, NextResponse } from 'next/server'
import { api } from '@/lib/api'

const API_SERVER_PORT = (process.env.API_SERVER_PORT ?? '8081').trim() || '8081'
const SEARCH_API_URL = (process.env.SEARCH_API_URL ?? '').trim()
const API_BASE_URL = (
  SEARCH_API_URL
  || process.env.API_PUBLIC_ROOT
  || `http://localhost:${API_SERVER_PORT}`
).trim().replace(/\/+$/, '')
const NEXT_PUBLIC_BASE_URL = (process.env.NEXT_PUBLIC_BASE_URL ?? '').trim()


export async function GET(request: NextRequest): Promise<NextResponse> {
  const incomingUrl = new URL(request.url)
  const targetUrl = new URL(api.auth.callback(), API_BASE_URL)
  targetUrl.search = incomingUrl.search

  const xfProto = request.headers.get('x-forwarded-proto') || ''
  const xfHost = request.headers.get('x-forwarded-host') || request.headers.get('host') || ''
  const forwardedOrigin = xfHost ? `${(xfProto || 'http')}://${xfHost}` : ''
  const origin = NEXT_PUBLIC_BASE_URL || forwardedOrigin || incomingUrl.origin

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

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
    const failureRedirect = new URL('/', origin)
    return NextResponse.redirect(failureRedirect.toString(), 303)
  }
}
