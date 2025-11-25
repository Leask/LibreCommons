'use client';

import { useState, useEffect, useRef } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import { Button } from '@/components/ui/button';
import Link from 'next/link';

import 'react-pdf/dist/Page/TextLayer.css';
import 'react-pdf/dist/Page/AnnotationLayer.css';

interface PdfViewerProps {
  url: string;
  title: string;
  authors: string[];
  onError?: (error: Error) => void;
}

export default function PdfViewer({ url, title, authors, onError }: PdfViewerProps) {
  const [numPages, setNumPages] = useState<number | null>(null);
  const [pageWidth, setPageWidth] = useState(800);
  const workerRef = useRef<Worker | null>(null);

  useEffect(() => {
    // Configure worker on client-side after component mounts
    const workerUrl = `//unpkg.com/pdfjs-dist@${pdfjs.version}/build/pdf.worker.min.mjs`;
    pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

    if (!workerRef.current) {
      try {
        const instance = new Worker(workerUrl, { type: 'module' });
        pdfjs.GlobalWorkerOptions.workerPort = instance;
        workerRef.current = instance;
      } catch (error) {
        console.warn('Failed to start PDF worker:', error);
      }
    }

    // Simple responsive width handler
    const handleResize = () => {
      const containerWidth = window.innerWidth - 32; // -32 for padding
      setPageWidth(Math.min(containerWidth, 1000));
    };

    handleResize(); // Initial call
    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
      if (workerRef.current) {
        workerRef.current.terminate();
        workerRef.current = null;
      }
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
      <div className="sticky top-0 z-50 w-full bg-background/95 backdrop-blur supports-[backdrop-filter]:bg-background/60 border-b p-4 shadow-sm">
        <div className="container mx-auto flex items-center justify-between gap-4">
           <div className="flex-1 min-w-0">
             <h1 className="text-lg font-semibold truncate text-foreground" title={title}>{title}</h1>
             {authors.length > 0 && (
               <p className="text-sm text-muted-foreground truncate" title={authors.join(', ')}>
                 {authors.join(', ')}
               </p>
             )}
           </div>
           <Button asChild variant="outline" size="sm">
             <Link href="/">Back to search</Link>
           </Button>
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
