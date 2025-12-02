'use client';

import { useState, useEffect } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
// Content-only PDF viewer; header removed

import 'react-pdf/dist/esm/Page/TextLayer.css';
import 'react-pdf/dist/esm/Page/AnnotationLayer.css';

interface PdfViewerProps {
  url: string;
  onError?: (error: Error) => void;
}

export default function PdfViewer({ url, onError }: PdfViewerProps) {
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
    <div className="w-full flex justify-center">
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
  );
}
