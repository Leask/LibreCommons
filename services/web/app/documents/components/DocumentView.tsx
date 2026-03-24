'use client';

import React, { useState, useEffect, useRef } from 'react';
import Link from 'next/link';
import { ChevronLeft, ExternalLink } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import type { Components } from 'react-markdown';
import remarkMath from 'remark-math';
import remarkGfm from 'remark-gfm';
import rehypeKatex from 'rehype-katex';
import rehypeRaw from 'rehype-raw';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider } from '@/components/ui/tooltip';
import dynamic from 'next/dynamic';
import { useRouter } from 'next/navigation';
import SearchInputArea from './SearchInputArea';
import { useTheme } from '@/components/theme/ThemeProvider';

// Dynamically import PdfViewer to disable SSR for it
const PdfViewer = dynamic(() => import('./PdfViewer'), { ssr: false });

const remarkPluginsConst = [remarkMath, remarkGfm];
const rehypePluginsConst = [rehypeRaw, rehypeKatex];
const markdownComponentsConst: Components = {
  table: ({ node, ...props }) => (
    <div 
      className="my-4 overflow-x-auto rounded-sm border border-gray-200"
    >
      <table className="w-full min-w-max divide-y divide-gray-300" {...props} />
    </div>
  ),
  thead: ({ node, ...props }) => <thead className="" {...props} />,
  th: ({ node, ...props }) => (
    <th className="px-3 py-3.5 text-left text-sm font-semibold text-gray-900 whitespace-nowrap" {...props} />
  ),
  td: ({ node, ...props }) => (
    <td className="px-3 py-4 text-sm text-gray-500 whitespace-nowrap" {...props} />
  ),
};

const MarkdownRenderer = React.memo(
  function MarkdownRenderer({ content }: { content: string }) {
    return (
      <ReactMarkdown
        remarkPlugins={remarkPluginsConst}
        rehypePlugins={rehypePluginsConst}
        components={markdownComponentsConst}
      >
        {content}
      </ReactMarkdown>
    );
  },
  (prev, next) => prev.content === next.content
);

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
  const router = useRouter();
  const { themeId } = useTheme();
  const themeBrandName = themeId === 'sage' ? 'SAGE' : 'II-Commons';
  const [showPdf, setShowPdf] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [isInputFocused, setIsInputFocused] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const [copiedOpen, setCopiedOpen] = useState(false);
  const handleCopyLink = () => {
    const currentUrl = typeof window !== 'undefined' ? window.location.href : '';
    if (currentUrl) {
      try { navigator.clipboard?.writeText(currentUrl); } catch {}
      setCopiedOpen(true);
      window.setTimeout(() => setCopiedOpen(false), 1800);
    }
  };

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

  const processedMarkdown = React.useMemo(() => {
    return markdown
      ? markdown.replace(/\$\$([\s\S]*?)\$\$/g, (_, inner: string) => {
          return `$$\n${(inner as string).trim()}\n$$`;
        })
      : markdown;
  }, [markdown]);


  const categories = Array.isArray(paper.categories) ? paper.categories : [];
  const doi = paper.doi;
  const pubDate = paper.pub_date;
  const hasValidPubDate = typeof pubDate === 'string' && pubDate.trim().length > 0 && !/^0{4}-0{2}-0{2}$/.test(pubDate) && !isNaN(Date.parse(pubDate));

  const organizations = Array.isArray(paper.organizations) ? paper.organizations : [];
  const journal = paper.journal || paper.extended?.source_slug;
  const instrument = paper.extended?.instrument;
  const jurisdictionName = paper.extended?.jurisdiction_name;
  const docStatus = paper.extended?.doc_status;
  const canonicalKey = paper.extended?.canonical_key;

  return (
    <div className="min-h-screen bg-background">
      <div className="fixed top-0 z-50 w-full bg-background backdrop-blur supports-[backdrop-filter]:bg-background px-4 pt-3 shadow-sm">
        <div className="w-full container mx-auto flex flex-col sm:flex-row items-center justify-between gap-2 sm:gap-4">
          <div className="w-full order-1 sm:order-0 self-start sm:self-unset relative flex-1 min-w-0 pl-8">
            <div className='absolute top-1/2 -translate-y-1/2 -left-4'>
              <Button asChild variant="outline" size="sm">
                <Link href="/">
                  <ChevronLeft className="h-4 w-4" />
                </Link>
              </Button>
            </div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold truncate text-foreground" title={title}>{title}</h1>
              {paper.url_source && (
                <TooltipProvider>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <a
                        href={paper.url_source}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-foreground"
                        aria-label="View original"
                      >
                        <ExternalLink className="h-4 w-4" />
                      </a>
                    </TooltipTrigger>
                    <TooltipContent className="bg-white text-black border border-input">View original</TooltipContent>
                  </Tooltip>
                </TooltipProvider>
              )}
            </div>
          </div>
          <div className="order-0 sm:order-1 flex items-center gap-3">
            {!!pdfUrl && (
              <div className="relative flex items-center rounded-md border border-muted-foreground bg-secondary shadow-sm overflow-hidden">
                <span className={`absolute inset-y-0 w-1/2 border border-2 bg-foreground rounded-md transition-all duration-200 ${showPdf ? 'left-1/2' : 'left-0'}`}></span>
                <Button
                  variant="ghost"
                  size="sm"
                  className={`relative z-10 rounded-none rounded-l-md w-20 sm:w-24 justify-center ${showPdf ? 'text-muted-foreground' : 'text-background'} hover:bg-transparent hover:text-muted-foreground`}
                  onClick={() => setShowPdf(false)}
                >
                  Markdown
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className={`relative z-10 rounded-none rounded-r-md w-20 sm:w-24 justify-center ${showPdf ? 'text-background' : 'text-muted-foreground'} hover:bg-transparent hover:text-muted-foreground`}
                  onClick={() => { setPdfError(null); setShowPdf(true); }}
                >
                  PDF
                </Button>
              </div>
            )}
            <TooltipProvider>
              <Tooltip open={copiedOpen}>
                <TooltipTrigger asChild>
                  <Button variant="secondary" size="sm" className="border border-muted-foreground" onClick={handleCopyLink}>
                    Power By {themeBrandName}
                    <ExternalLink className="h-4 w-4 ml-1" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent className="bg-white text-black border border-input">Page link copied</TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
        </div>
      </div>
      <div className="fixed top-0 left-0 right-0 h-[90px] sm:h-[56px] z-30 border-b bg-background" />
      <div className="pt-[90px] sm:pt-[56px] relative z-40 w-full bg-background backdrop-blur supports-[backdrop-filter]:bg-background border-b px-4 pb-3 shadow-sm">
        <div className="container mx-auto pl-8">
          {authors.length > 0 && (
            <p className="text-sm text-muted-foreground truncate" title={authors.join(', ')}>
              <span className="font-semibold text-foreground">Authors:</span> <span className="text-foreground opacity-65">{authors.join(', ')}</span>
            </p>
          )}
          {authors.length === 0 && organizations.length > 0 && (
            <p className="text-sm text-muted-foreground truncate" title={organizations.join(', ')}>
              <span className="font-semibold text-foreground">Organizations:</span> <span className="text-foreground opacity-65">{organizations.join(', ')}</span>
            </p>
          )}
          {hasValidPubDate && (
            <p className="text-xs text-muted-foreground">
              <span className="font-semibold text-foreground">Publish Date:</span> <span className="text-foreground opacity-65">{pubDate}</span>
            </p>
          )}
          {categories.length > 0 && (
            <p className="text-xs text-muted-foreground truncate" title={categories.join(', ')}>
              <span className="font-semibold text-foreground">Categories:</span> <span className="text-foreground opacity-65">{categories.join(', ')}</span>
            </p>
          )}
          {(instrument || jurisdictionName || docStatus) && (
            <p className="text-xs text-muted-foreground truncate">
              <span className="font-semibold text-foreground">Policy Meta:</span>{' '}
              <span className="text-foreground opacity-65">
                {[
                  instrument && `Instrument: ${instrument}`,
                  jurisdictionName && `Jurisdiction: ${jurisdictionName}`,
                  docStatus && `Status: ${docStatus}`
                ].filter(Boolean).join(' | ')}
              </span>
            </p>
          )}
          {journal && (
            <p className="text-xs text-muted-foreground truncate" title={journal}>
              <span className="font-semibold text-foreground">Source:</span> <span className="text-foreground opacity-65">{journal}</span>
            </p>
          )}
          {canonicalKey && (
            <p className="text-xs text-muted-foreground truncate" title={canonicalKey}>
              <span className="font-semibold text-foreground">Canonical Key:</span> <span className="text-foreground opacity-65">{canonicalKey}</span>
            </p>
          )}
          {doi && (
            <p className="text-xs text-muted-foreground">
              <span className="font-semibold text-foreground">Doi:</span>{' '}
              <a
                href={doi.startsWith('http') ? doi : `https://doi.org/${doi}`}
                target="_blank"
                rel="noopener noreferrer"
                className="text-brand-accent hover:underline"
              >
                {doi}
              </a>
            </p>
          )}
        </div>
      </div>
      <div className="container mx-auto p-4 pb-60">
        {canRenderPdf && pdfUrl ? (
          <PdfViewer
            url={pdfUrl}
            onError={() => setPdfError('Unable to load PDF')}
          />
        ) : error ? (
          <div className="text-muted-foreground dark:text-white/70 text-sm">
            <p className="mb-2">Unable to load this markdown.</p>
            <p className="break-words">Reason: {error}</p>
          </div>
        ) : processedMarkdown ? (
          <div className="w-full max-w-[1000px] mx-auto hyphens-auto break-words prose prose-sm bg-white text-black px-4 py-6 sm:px-16 sm:py-24 prose-p:text-black prose-headings:text-black prose-strong:text-black prose-code:text-black prose-pre:bg-white prose-pre:text-black prose-pre:border prose-pre:border-input prose-pre:rounded-md prose-pre:shadow-sm [content-visibility:auto] [contain-intrinsic-size:50px]">
            <MarkdownRenderer content={processedMarkdown} />
          </div>
        ) : (
          <div className="text-muted-foreground dark:text-white/70 text-sm">
            <p className="mb-2">Markdown not available.</p>
            <p className="break-words">Identifier: {identifier}</p>
          </div>
        )}
      </div>
      <SearchInputArea
        input={input}
        setInput={setInput}
        loading={false}
        isSageTheme={themeId === 'sage'}
        isInputFocused={isInputFocused}
        setIsInputFocused={setIsInputFocused}
        textareaRef={textareaRef}
        placeholderText={"Ask about this document"}
        chatBrandName={"II-Commons"}
        onSend={(overrideText) => {
          const text = (overrideText ?? input).trim();
          if (!text) return;
          const currentUrl = typeof window !== 'undefined' ? window.location.href : '';
          const q = `[${title || identifier}](${currentUrl}) ${text}`;
          router.push(`/?q=${encodeURIComponent(q)}`);
        }}
      />
    </div>
  );
}
