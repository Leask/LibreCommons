import { NextRequest, NextResponse } from 'next/server'
import { api } from '@/lib/api'

export async function GET(request: NextRequest): Promise<NextResponse> {
  const incomingUrl = new URL(request.url)
  console.log('incomingUrl:', incomingUrl)
  // Use bracket notation to prevent build-time inlining of NEXT_PUBLIC_ variables
  const envPublicBase = process.env['NEXT_PUBLIC_BASE_URL'] || process.env.BASE_URL || ''
  console.log('NEXT_PUBLIC_BASE_URL:', envPublicBase)
  const publicBase = envPublicBase.trim()
  const apiBaseUrl = (process.env.SEARCH_API_URL ?? 'http://localhost:8081').trim()
  console.log('SEARCH_API_URL:', apiBaseUrl)
  const targetUrl = new URL(api.auth.callback(), apiBaseUrl)
  console.log('targetUrl:', targetUrl)
  targetUrl.search = incomingUrl.search

  try {
    const backendResponse = await fetch(targetUrl, {
      method: 'GET',
      headers: {
        cookie: request.headers.get('cookie') ?? '',
      },
      redirect: 'manual',
    })

    const xfProto = request.headers.get('x-forwarded-proto')
    const xfHost = request.headers.get('x-forwarded-host')
    console.log('x-forwarded-proto:', xfProto)
    console.log('x-forwarded-host:', xfHost)
    // Fallback to host header if x-forwarded-host is missing, but prefer x-forwarded-host
    const effectiveHost = xfHost || request.headers.get('host')
    
    let forwardedOrigin = ''
    if (effectiveHost) {
      const proto = xfProto || (process.env.NODE_ENV === 'production' ? 'https' : 'http')
      forwardedOrigin = `${proto}://${effectiveHost}`
      console.log('forwardedOrigin:', forwardedOrigin)
    }

    // Priority: 1. Configured Public URL, 2. Forwarded Headers, 3. Request URL (container fallback)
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