import React from 'react'
import { api, encodeIdentifier } from '@/lib/api'
import DocumentView from '../components/DocumentView'
import { resolveThemeAndMode } from '@/components/theme/themes'

type PageProps = { params: Promise<{ identifier: string }> }
type PaperMeta = {
  paper?: {
    title?: string
    authors?: string[]
    organizations?: string[]
    journal?: string
    doi?: string
    categories?: string[]
    pub_date?: string
    url_source?: string
    url_markdown?: string
    abstract?: string
    introduction?: string
    extended?: {
      url_pdf?: string
      issuing_body?: string
      instrument?: string
      jurisdiction_name?: string
      doc_status?: string
      canonical_key?: string
      source_slug?: string
    }
  }
}

const resolvedThemeConfig = resolveThemeAndMode(process.env.NEXT_PUBLIC_DEMOSITE_THEME)
const themeBrandName = resolvedThemeConfig.theme.id === 'sage' ? 'SAGE' : 'II-Commons'

export const dynamic = 'force-dynamic'

const parseIdentifier = (raw: string) => {
  const decoded = decodeURIComponent(raw)
  const [source, idType, value] = decoded.split(':')
  return {
    decoded,
    source: source || 'document',
    idType: idType || '',
    value: value || decoded,
  }
}

/**
 * Generate metadata for the document page.
 */
export async function generateMetadata({ params }: PageProps) {
  const { identifier } = await params
  const { decoded, source } = parseIdentifier(identifier)
  const ogImageUrl = api.preview.imageUrl(decoded)
  const documentUrl = `/documents/${encodeIdentifier(decoded)}`
  // Attempt to hydrate title from meta for better SEO/snippets
  try {
    const res = await api.meta.fetchByIdentifier(decoded)
    if (res.ok) {
      const meta = await res.json().catch(() => null) as PaperMeta | null
      const paperTitle = meta?.paper?.title
      if (paperTitle && paperTitle.trim()) {
        const t = paperTitle.trim()
        const rawDesc = meta?.paper?.abstract ?? meta?.paper?.introduction ?? ''
        const desc1 = rawDesc.replace(/\{TABLE:[^}]+\}/g, ' ').replace(/\[[0-9]+(?:-[0-9]+)?\]/g, ' ').replace(/[\n\r]+/g, ' ').replace(/\s+/g, ' ').trim()
        const maxLen = 300
        const desc = desc1.length > maxLen ? (desc1.slice(0, maxLen).replace(/\s+\S*$/, '') + '…') : desc1
        return {
          title: t,
          description: desc,
          openGraph: {
            title: t,
            description: desc,
            url: documentUrl,
            siteName: themeBrandName,
            locale: 'en_US',
            type: 'website',
            images: [ogImageUrl],
          },
          twitter: {
            card: 'summary_large_image',
            title: t,
            description: desc,
            images: [ogImageUrl],
          },
        }
      }
    }
  } catch { /* ignore */ }
  const fallback = `${source} ${decoded}`
  return {
    title: fallback,
    openGraph: {
      title: fallback,
      description: '',
      url: documentUrl,
      siteName: themeBrandName,
      locale: 'en_US',
      type: 'website',
      images: [ogImageUrl],
    },
    twitter: {
      card: 'summary_large_image',
      title: fallback,
      description: '',
      images: [ogImageUrl],
    },
  }
}

/**
 * Server-side rendered document page.
 * Fetches markdown on the server using the unified identifier so search engines can index content.
 */
export default async function DocumentPage({ params }: PageProps) {
  const { identifier } = await params
  const { decoded, source } = parseIdentifier(identifier)

  let markdown = ''
  let error: string | null = null
  let meta: PaperMeta | null = null

  try {
    const [metaRes, mdRes] = await Promise.all([
      api.meta.fetchByIdentifier(decoded),
      api.markdown.fetchByIdentifier(decoded),
    ])

    if (metaRes.ok) {
      meta = await metaRes.json().catch(() => null)
    }
    
    if (!mdRes.ok) {
      error = `Markdown not available (${mdRes.status})`
    } else {
      const raw = await mdRes.text().catch(() => '')
      if (raw) {
        try {
          const payload = JSON.parse(raw) as { markdown?: string }
          markdown = typeof payload.markdown === 'string' ? payload.markdown : raw
        } catch {
          markdown = raw
        }
      }
    }
  } catch (e) {
    console.error('Error fetching markdown:', e)
    error = e instanceof Error ? e.message : 'Failed to load markdown'
  }

  // Calculate logic for PDF display
  // Requirement: Use PDF if the first line is "**PREVIEW ONLY**" and a PDF URL exists.
  const firstLine = markdown.split('\n')[0]?.trim() ?? ''
  const pdfUrl = meta?.paper?.extended?.url_pdf
  const shouldUsePdf = (firstLine === '**PREVIEW ONLY**') && !!pdfUrl

  return (
    <DocumentView
      markdown={markdown}
      error={error}
      meta={meta}
      identifier={decoded}
      source={source}
      shouldUsePdf={shouldUsePdf}
      pdfUrl={pdfUrl}
    />
  )
}
