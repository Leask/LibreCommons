'use client';

import React, { useState, useEffect } from 'react';
import Link from 'next/link';
import { ArrowLeft } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkMath from 'remark-math';
import remarkGfm from 'remark-gfm';
import rehypeMathjax from 'rehype-mathjax/chtml';
import rehypeRaw from 'rehype-raw';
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
    const categories = Array.isArray(meta?.paper?.categories) ? meta?.paper?.categories : [];
    const pubDate = meta?.paper?.pub_date;
    const doi = meta?.paper?.doi;
    const sourceUrl = meta?.paper?.url_source;
    const markdownUrl = meta?.paper?.url_markdown;
    return (
      <PdfViewer
        url={pdfUrl}
        title={title}
        authors={authors}
        pubDate={pubDate}
        categories={categories}
        doi={doi}
        sourceUrl={sourceUrl}
        markdownUrl={markdownUrl}
        onError={() => setPdfError('Unable to load PDF')}
      />
    );
  }

  const categories = Array.isArray(paper.categories) ? paper.categories : [];
  const doi = paper.doi;
  const pubDate = paper.pub_date;
  const sourceUrl = paper.url_source;

  return (
    <div className="flex flex-col min-h-screen bg-background">
      <div className="sticky top-0 z-50 w-full bg-background/90 backdrop-blur supports-[backdrop-filter]:bg-background/60 border-b py-6 px-4 shadow-sm">
        <div className="container mx-auto flex items-start justify-between gap-4">
          <div className="flex-1 min-w-0">
            <h1 className="text-lg font-semibold truncate text-foreground" title={title}>{title}</h1>
            {authors.length > 0 && (
              <p className="text-sm text-muted-foreground truncate" title={authors.join(', ')}>
                <span className="font-semibold text-foreground">Authors:</span> <span className="text-foreground opacity-65">{authors.join(', ')}</span>
              </p>
            )}
            {pubDate && (
              <p className="text-xs text-muted-foreground">
                <span className="font-semibold text-foreground">Publish Date:</span> <span className="text-foreground opacity-65">{pubDate}</span>
              </p>
            )}
            {categories.length > 0 && (
              <p className="text-xs text-muted-foreground truncate" title={categories.join(', ')}>
                <span className="font-semibold text-foreground">Categories:</span> <span className="text-foreground opacity-65">{categories.join(', ')}</span> 
              </p>
            )}
          </div>
          <div className="flex items-center gap-2">
            {sourceUrl ? (
              <Button asChild variant="outline" size="sm">
                <a href={sourceUrl} target="_blank" rel="noopener noreferrer">Open Origin</a>
              </Button>
            ) : null}
            {pdfUrl ? (
              <Button asChild variant="outline" size="sm">
                <a href={pdfUrl} target="_blank" rel="noopener noreferrer">Open PDF</a>
              </Button>
            ) : null}
            {doi ? (
              <Button asChild variant="outline" size="sm">
                <a href={`https://doi.org/${doi}`} target="_blank" rel="noopener noreferrer">DOI</a>
              </Button>
            ) : null}
            <Button asChild variant="outline" size="sm">
              <Link href="/">
                <ArrowLeft className="h-2 w-2" />
                Back to search
              </Link>
            </Button>
          </div>
        </div>
      </div>
      <div className="flex-1 container mx-auto p-4">
        {pdfError ? (
          <div className="mb-4 text-sm text-muted-foreground">
            Unable to load PDF, showing markdown instead.
          </div>
        ) : null}
        {error ? (
          <div className="text-muted-foreground dark:text-white/70 text-sm">
            <p className="mb-2">Unable to load this markdown.</p>
            <p className="break-words">Reason: {error}</p>
          </div>
        ) : (
          markdown ? (
            <div className="prose prose-sm w-full max-w-[1000px] mx-auto text-foreground dark:text-white prose-p:text-foreground dark:prose-p:text-white prose-headings:text-foreground dark:prose-headings:text-white prose-strong:text-foreground dark:prose-strong:text-white prose-code:text-foreground dark:prose-code:text-white">
              <ReactMarkdown
                remarkPlugins={[remarkMath, remarkGfm]}
                rehypePlugins={[
                  rehypeRaw,
                  [rehypeMathjax, {
                    tex: { tags: 'ams' },
                    chtml: {
                      fontURL: 'https://cdn.jsdelivr.net/npm/mathjax@3/es5/output/chtml/fonts/woff-v2'
                    },
                    enableMenu: false
                  }],
                ]}
              >
                {markdown}
              </ReactMarkdown>
            </div>
          ) : (
            <div className="text-muted-foreground dark:text-white/70 text-sm">
              <p className="mb-2">Markdown not available.</p>
              <p className="break-words">Identifier: {identifier}</p>
            </div>
          )
        )}
      </div>
    </div>
  );
}
