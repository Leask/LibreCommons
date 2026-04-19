-- Rebuild PubMed BM25 indexes on psql_bm25s.
--
-- Uses scalar text indexes with the query-first `eventual` maintenance policy
-- for large RAG / AI knowledge-base tables.
--
-- `CREATE INDEX CONCURRENTLY` cannot run inside an explicit transaction.
--
-- Run from repo root:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
--       -f scripts/add_ts_pubmed_bm25_indexes.sql

\timing on

CREATE EXTENSION IF NOT EXISTS psql_bm25s;

DROP INDEX CONCURRENTLY IF EXISTS commons.data_pubmed__title__bm25_idx;
DROP INDEX CONCURRENTLY IF EXISTS commons.data_pubmed__abstract__bm25_idx;
DROP INDEX CONCURRENTLY IF EXISTS commons.data_pubmed__introduction__bm25_idx;

CREATE INDEX CONCURRENTLY data_pubmed__title__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(title, '')) <> '';

CREATE INDEX CONCURRENTLY data_pubmed__abstract__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (abstract)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX CONCURRENTLY data_pubmed__introduction__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (introduction)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(introduction, '')) <> '';

-- Verification
SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'commons'
  AND indexname IN (
    'data_pubmed__title__bm25_idx',
    'data_pubmed__abstract__bm25_idx',
    'data_pubmed__introduction__bm25_idx'
  )
ORDER BY indexname;
