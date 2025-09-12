import { NextRequest, NextResponse } from 'next/server'

// We don't expect introductions in the markdown we serve.
// As a safeguard against accidental inclusion, strip any 'Introduction' section.
// Handles ATX-style headings (#, ##, ...) and Setext-style (underlined) headings.
function stripIntroduction(md: string): string {
  const lines = md.split(/\r?\n/)
  const out: string[] = []
  let skipping = false

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]

    // Detect ATX heading like: ## Introduction
    const atxMatch = line.match(/^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$/)
    if (!skipping && atxMatch && /\bintroduction\b/i.test(atxMatch[1].trim())) {
      skipping = true
      continue
    }

    // Detect Setext heading: "Introduction" followed by ===== or -----
    if (!skipping && /\bintroduction\b/i.test(line.trim())) {
      const next = lines[i + 1] ?? ''
      if (/^\s{0,3}(=+|-+)\s*$/.test(next)) {
        skipping = true
        i++ // skip the underline line as well
        continue
      }
    }

    if (skipping) {
      // Stop skipping when the next ATX heading starts
      if (/^\s{0,3}#{1,6}\s+/.test(line)) {
        skipping = false
        // fall through to push this heading line
      } else {
        // Or when encountering a Setext-style heading (line + underline)
        const next = lines[i + 1] ?? ''
        if (/^\s{0,3}(=+|-+)\s*$/.test(next) && line.trim().length > 0) {
          skipping = false
          out.push(line)
          out.push(next)
          i++
          continue
        }
        continue
      }
    }

    out.push(line)
  }

  return out.join('\n')
}

export async function GET(
  _req: NextRequest,
  { params }: { params: Promise<{ hash: string }> }
) {
  const base = process.env.SEARCH_API_URL
  const { hash } = await params
  if (!base || !hash) {
    return new NextResponse('Missing configuration or hash', { status: 400 })
  }
  try {
    const res = await fetch(`${base}/api/v1/arxiv/md/${hash}`, {
      headers: { accept: 'text/markdown, text/plain, */*' },
      // Ensure this proxy is not statically cached forever
      next: { revalidate: 300 },
    })
    if (!res.ok) {
      return new NextResponse('Failed to fetch markdown', { status: res.status })
    }
    const text = await res.text()
    const sanitized = stripIntroduction(text)
    return new NextResponse(sanitized, {
      status: 200,
      headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
    })
  } catch {
    return new NextResponse('Upstream error', { status: 502 })
  }
}
