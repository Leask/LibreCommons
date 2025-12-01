import React from 'react'
import { api } from '@/lib/api'
import DocumentView from '../components/DocumentView'
import fs from 'fs/promises'

type PageProps = { params: Promise<{ identifier: string }> }
type PaperMeta = {
  paper?: {
    title?: string
    authors?: string[]
    journal?: string
    doi?: string
    categories?: string[]
    pub_date?: string
    url_source?: string
    url_markdown?: string
    extended?: {
      url_pdf?: string
    }
  }
}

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
  // Attempt to hydrate title from meta for better SEO/snippets
  try {
    const res = await api.meta.fetchByIdentifier(decoded)
    if (res.ok) {
      const meta = await res.json().catch(() => null) as PaperMeta | null
      const paperTitle = meta?.paper?.title
      if (paperTitle && paperTitle.trim()) {
        return { title: paperTitle.trim() }
      }
    }
  } catch { /* ignore */ }
  return { title: `${source} ${decoded}` }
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
    const metaRes = await api.meta.fetchByIdentifier(decoded)
    if (metaRes.ok) {
      meta = await metaRes.json().catch(() => null)
    }
    const localMdPath = 'D:/coding/ii/II-Commons-dev/new-markdown.md'
    const localMd = await fs.readFile(localMdPath, 'utf8').catch(() => '')
    if (localMd && localMd.trim().length > 0) {
      markdown = localMd
      error = null
    } else {
      const mdRes = await api.markdown.fetchByIdentifier(decoded)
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
    }
  } catch (e) {
    console.error('Error fetching markdown:', e)
    error = e instanceof Error ? e.message : 'Failed to load markdown'
  }

  // Calculate logic for PDF display
  // Requirement: If markdown content < 10 paragraphs and PDF URL exists, use PDF.
  // We use a simple heuristic for paragraphs: splitting by double newlines.
  const paragraphCount = markdown.trim().split(/\n\s*\n/).filter(p => p.trim().length > 0).length
  const pdfUrl = meta?.paper?.extended?.url_pdf
  const shouldUsePdf = paragraphCount < 10 && !!pdfUrl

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
