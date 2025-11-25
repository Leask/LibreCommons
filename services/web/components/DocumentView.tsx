'use client';

import React, { useState, useEffect } from 'react';
import Link from 'next/link';
import ReactMarkdown from 'react-markdown';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import dynamic from 'next/dynamic';

// Dynamically import PdfViewer to disable SSR for it
const PdfViewer = dynamic(() => import('./PdfViewer'), { ssr: false });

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

interface DocumentViewProps {
  markdown: string;
  error: string | null;
  meta: PaperMeta | null;
  identifier: string;
  source: string;
  shouldUsePdf: boolean;
  pdfUrl?: string;
}

export default function DocumentView({
  markdown,
  error,
  meta,
  identifier,
  source,
  shouldUsePdf,
  pdfUrl,
}: DocumentViewProps) {
  const [showPdf, setShowPdf] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);

  useEffect(() => {
    if (shouldUsePdf && pdfUrl) {
      setShowPdf(true);
      setPdfError(null);
    } else {
      setShowPdf(false);
    }
  }, [shouldUsePdf, pdfUrl]);

  const paper = meta?.paper || {};
  const title = paper.title || `${source}: ${identifier}`;
  const authors = Array.isArray(paper.authors) ? paper.authors : [];

  const canRenderPdf = showPdf && pdfUrl && !pdfError;

  if (canRenderPdf && pdfUrl) {
    return (
      <PdfViewer
        url={pdfUrl}
        title={title}
        authors={authors}
        onError={() => setPdfError('Unable to load PDF')}
      />
    );
  }

  // Standard Markdown View
  const categories = Array.isArray(paper.categories) ? paper.categories : [];
  const journal = paper.journal;
  const doi = paper.doi;
  const pubDate = paper.pub_date;
  const sourceUrl = paper.url_source;
  const markdownUrl = paper.url_markdown;

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <Card className="theme-doc-card">
          <CardHeader className="space-y-2">
            <CardTitle className="text-2xl text-foreground break-words">{ title }</CardTitle>
            <div className="flex gap-2">
              { sourceUrl ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ sourceUrl } target="_blank" rel="noopener noreferrer">Open Source</a>
                </Button>
              ) : null }
              { markdownUrl ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ markdownUrl } target="_blank" rel="noopener noreferrer">Download Markdown</a>
                </Button>
              ) : null }
              { doi ? (
                <Button asChild variant="outline" size="sm" className="text-xs px-3 py-1 h-auto">
                  <a href={ `https://doi.org/${doi}` } target="_blank" rel="noopener noreferrer">DOI</a>
                </Button>
              ) : null }
              <Button asChild variant="ghost" size="sm" className="text-xs px-3 py-1 h-auto">
                <Link href="/">← Back to search</Link>
              </Button>
            </div>
            <div className="space-y-1 text-sm text-muted-foreground">
              <div className="flex flex-wrap gap-2">
                <span className="font-semibold text-foreground">ID:</span>
                <span className="break-all">{ identifier }</span>
              </div>
              { authors.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Authors:</span>
                  <span className="break-words">{ authors.join(', ') }</span>
                </div>
              ) }
              { journal && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Journal:</span>
                  <span className="break-words">{ journal }</span>
                </div>
              ) }
              { pubDate && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Publish Date:</span>
                  <span>{ pubDate }</span>
                </div>
              ) }
              { categories.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  <span className="font-semibold text-foreground">Categories:</span>
                  <span className="break-words">{ categories.join(', ') }</span>
                </div>
              ) }
            </div>
          </CardHeader>
          <CardContent>
            { pdfError ? (
              <div className="mb-4 text-sm text-muted-foreground">
                Unable to load PDF, showing markdown instead.
              </div>
            ) : null }
            { error ? (
              <div className="text-muted-foreground dark:text-white/70 text-sm">
                <p className="mb-2">Unable to load this markdown.</p>
                <p className="break-words">Reason: { error }</p>
              </div>
            ) : (
              markdown ? (
                <div className="prose prose-sm max-w-none text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white">
                  <ReactMarkdown>{ markdown }</ReactMarkdown>
                </div>
              ) : (
                <div className="text-muted-foreground dark:text-white/70 text-sm">
                  <p className="mb-2">Markdown not available.</p>
                  <p className="break-words">Identifier: { identifier }</p>
                </div>
              )
            ) }
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
