import type { Metadata } from 'next';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';

export const metadata: Metadata = {
  title: 'Privacy Notice',
};

async function getPrivacyMarkdown(): Promise<string> {
  const filePath = path.join(process.cwd(), 'content', 'privacy.md');
  return readFile(filePath, 'utf8');
}

export default async function PrivacyPage() {
  const markdown = await getPrivacyMarkdown();

  return (
    <div className="theme-page-surface min-h-screen">
      <div className="container mx-auto px-4 py-10">
        <div className="mx-auto max-w-4xl">
          <Card className="theme-doc-card">
            <CardHeader className="space-y-2">
              <CardTitle className="text-2xl text-foreground">
                Privacy Notice
              </CardTitle>
            </CardHeader>
            <CardContent>
              <div className="prose prose-sm max-w-none text-black prose-p:text-black prose-headings:text-black prose-strong:text-black prose-code:text-black prose-pre:text-black prose-blockquote:text-black prose-a:text-black hover:prose-a:text-black/80 prose-ul:text-black prose-ol:text-black prose-li:text-black prose-ul:marker:text-black/80 prose-ol:marker:text-black/80">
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
