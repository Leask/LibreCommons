import { NextRequest, NextResponse } from 'next/server'

const ALLOWED_IDENTIFIER_TYPES = ['article_id', 'pmid', 'pmcid', 'doi', 'uuid'] as const
const ALLOWED_IDENTIFIER_TYPE_SET = new Set<string>(ALLOWED_IDENTIFIER_TYPES)
type IdentifierType = (typeof ALLOWED_IDENTIFIER_TYPES)[number]

function normalizeIdentifierType(value: string | null | undefined): IdentifierType | null {
  if (!value) return null
  const normalized = value.trim().toLowerCase()
  return ALLOWED_IDENTIFIER_TYPE_SET.has(normalized) ? (normalized as IdentifierType) : null
}

function decodeSegments(raw: string[] | string | undefined): string[] {
  if (!raw) return []
  const values = Array.isArray(raw) ? raw : [raw]
  return values
    .map((value) => decodeURIComponent(String(value)))
    .filter((value) => value.length > 0)
}

function buildError(message: string, status: number) {
  return NextResponse.json({ error: message }, { status })
}

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ identifier: string[] }> }
) {
  const base = process.env.SEARCH_API_URL
  const { identifier: rawSegments } = await params
  const decodedSegments = decodeSegments(rawSegments)
  const searchParams = request.nextUrl?.searchParams
  const explicitType = normalizeIdentifierType(searchParams?.get('identifier_type'))

  if (!base) {
    return buildError('Missing configuration', 400)
  }
  if (!decodedSegments.length) {
    return buildError('Missing identifier', 400)
  }

  let identifierType = explicitType
  let identifierSegments = decodedSegments

  if (!identifierType && decodedSegments.length > 1) {
    const [maybeType, ...rest] = decodedSegments
    const normalizedType = normalizeIdentifierType(maybeType)
    if (normalizedType) {
      identifierType = normalizedType
      identifierSegments = rest
    }
  }

  const identifier = identifierSegments.join('/')

  if (!identifier) {
    return buildError('Missing identifier', 400)
  }

  const trimmedBase = base.endsWith('/') ? base.slice(0, -1) : base
  const upstreamUrl = new URL(
    `${trimmedBase}/api/v1/pubmed/article/${encodeURIComponent(identifier)}`
  )
  if (identifierType) {
    upstreamUrl.searchParams.set('identifier_type', identifierType)
  }

  try {
    const res = await fetch(upstreamUrl.toString(), {
      headers: { accept: 'application/json' },
    })

    if (!res.ok) {
      let detail: unknown = null
      try {
        detail = await res.json()
      } catch {
        detail = await res.text().catch(() => null)
      }

      const message =
        (detail &&
          typeof detail === 'object' &&
          'detail' in detail &&
          typeof (detail as { detail?: unknown }).detail === 'string'
          ? (detail as { detail: string }).detail
          : null) || 'Upstream error'

      return buildError(message, res.status)
    }

    const data = await res.json()
    return NextResponse.json(data)
  } catch (error) {
    console.error('PubMed by-id error:', error)
    return buildError('Upstream error', 502)
  }
}
