-- Add missing BM25 indexes for PubMed ts tables.
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/add_ts_pubmed_bm25_indexes.sql

BEGIN;

CREATE INDEX IF NOT EXISTS ts_pubmed_article_abstracts_bm25_idx
ON pubmed.ts_pubmed_article_abstracts
USING bm25 (article_id, abstract_text)
WITH (key_field = article_id);

CREATE INDEX IF NOT EXISTS ts_pubmed_article_introductions_bm25_idx
ON pubmed.ts_pubmed_article_introductions
USING bm25 (article_id, introduction_text)
WITH (key_field = article_id);

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'pubmed'
  AND indexname IN (
    'ts_pubmed_article_abstracts_bm25_idx',
    'ts_pubmed_article_introductions_bm25_idx'
  )
ORDER BY indexname;
