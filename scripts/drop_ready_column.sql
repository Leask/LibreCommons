
-- Drop 'ready' column from pubmed.ts_pubmed_articles
ALTER TABLE pubmed.ts_pubmed_articles DROP COLUMN IF EXISTS ready;
