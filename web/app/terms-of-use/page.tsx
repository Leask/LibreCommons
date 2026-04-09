import type { Metadata } from 'next';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';

export const metadata: Metadata = {
  title: 'Terms of Use',
};

async function getTermsMarkdown(): Promise<string> {
  const filePath = path.join(process.cwd(), 'content', 'terms-of-use.md');
  return readFile(filePath, 'utf8');
}

export default async function TermsOfUsePage() {
  const markdown = await getTermsMarkdown();

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <div className="mx-auto max-w-4xl">
          <Card className="theme-doc-card">
            <CardHeader className="space-y-2">
              <CardTitle className="text-2xl text-foreground">
                Terms of Use
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="prose prose-sm max-w-none text-white prose-p:text-white prose-headings:text-white prose-strong:text-white prose-code:text-white prose-pre:text-white prose-blockquote:text-white prose-a:text-white hover:prose-a:text-white/80 prose-ul:text-white prose-ol:text-white prose-li:text-white prose-ul:marker:text-white/80 prose-ol:marker:text-white/80">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {markdown}
                </ReactMarkdown>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
