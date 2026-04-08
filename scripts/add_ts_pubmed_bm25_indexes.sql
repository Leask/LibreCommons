-- Rebuild PubMed BM25 indexes on psql_bm25s.
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/add_ts_pubmed_bm25_indexes.sql

BEGIN;

CREATE EXTENSION IF NOT EXISTS psql_bm25s;

DROP INDEX IF EXISTS pubmed.ts_pubmed_articles_title_bm25_idx;
DROP INDEX IF EXISTS pubmed.ts_pubmed_article_abstracts_bm25_idx;
DROP INDEX IF EXISTS pubmed.ts_pubmed_article_introductions_bm25_idx;

CREATE INDEX ts_pubmed_articles_title_bm25_idx
ON pubmed.ts_pubmed_articles
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(title, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(title, '')) <> '';

CREATE INDEX IF NOT EXISTS ts_pubmed_article_abstracts_bm25_idx
ON pubmed.ts_pubmed_article_abstracts
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(abstract_text, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(abstract_text, '')) <> '';

CREATE INDEX IF NOT EXISTS ts_pubmed_article_introductions_bm25_idx
ON pubmed.ts_pubmed_article_introductions
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(introduction_text, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(introduction_text, '')) <> '';

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'pubmed'
  AND indexname IN (
    'ts_pubmed_articles_title_bm25_idx',
    'ts_pubmed_article_abstracts_bm25_idx',
    'ts_pubmed_article_introductions_bm25_idx'
  )
ORDER BY indexname;
