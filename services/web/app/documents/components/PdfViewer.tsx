'use client';

import { useState, useEffect } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import { Button } from '@/components/ui/button';
import Link from 'next/link';
import { ArrowLeft } from 'lucide-react';

import 'react-pdf/dist/esm/Page/TextLayer.css';
import 'react-pdf/dist/esm/Page/AnnotationLayer.css';

interface PdfViewerProps {
  url: string;
  title: string;
  authors: string[];
  pubDate?: string;
  categories?: string[];
  doi?: string;
  sourceUrl?: string;
  markdownUrl?: string;
  onError?: (error: Error) => void;
}

export default function PdfViewer({ url, title, authors, pubDate, categories = [], doi, sourceUrl, markdownUrl, onError }: PdfViewerProps) {
  const [numPages, setNumPages] = useState<number | null>(null);
  const [pageWidth, setPageWidth] = useState(800);

  useEffect(() => {
    // Configure worker on client-side after component mounts
    const workerUrl =
      `https://unpkg.com/pdfjs-dist@${pdfjs.version}/build/pdf.worker.min.js`;
    pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

    // Simple responsive width handler
    const handleResize = () => {
      const containerWidth = window.innerWidth - 32; // -32 for padding
      setPageWidth(Math.min(containerWidth, 1000));
    };

    handleResize(); // Initial call
    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
    };
  }, []); // Empty dependency array means this runs once on mount

  function onDocumentLoadSuccess({ numPages }: { numPages: number }) {
    setNumPages(numPages);
  }

  function onDocumentError(error: Error) {
    if (onError) {
      onError(error);
    }
  }

  return (
    <div className="flex flex-col min-h-screen bg-background">
      {/* Sticky Header */}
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
            {Array.isArray(categories) && categories.length > 0 && (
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
            {markdownUrl ? (
              <Button asChild variant="outline" size="sm">
                <a href={markdownUrl} target="_blank" rel="noopener noreferrer">Open Markdown</a>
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

      {/* PDF Content */}
      <div className="flex-1 container mx-auto p-4 flex justify-center">
        <Document
          file={url}
          onLoadSuccess={onDocumentLoadSuccess}
          onLoadError={onDocumentError}
          onSourceError={onDocumentError}
          className="flex flex-col gap-4"
          loading={<div className="text-center p-4 text-foreground">Loading PDF...</div>}
          error={<div className="text-destructive p-4">Failed to load PDF.</div>}
        >
          {numPages && Array.from(new Array(numPages), (el, index) => (
            <Page
              key={`page_${index + 1}`}
              pageNumber={index + 1}
              width={pageWidth}
              className="shadow-md bg-white" // PDF pages usually look better on white
              renderTextLayer={true}
              renderAnnotationLayer={true}
            />
          ))}
        </Document>
      </div>
    </div>
  );
}
