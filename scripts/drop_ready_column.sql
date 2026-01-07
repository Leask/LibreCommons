
-- Drop 'ready' column from ts_arxiv
ALTER TABLE ts_arxiv DROP COLUMN IF EXISTS ready;

-- Drop 'ready' column from pubmed.ts_pubmed_articles
ALTER TABLE pubmed.ts_pubmed_articles DROP COLUMN IF EXISTS ready;
