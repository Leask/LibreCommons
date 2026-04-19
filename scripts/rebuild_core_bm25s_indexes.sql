-- Rebuild the core service BM25 indexes on psql_bm25s.
--
-- This script uses scalar text indexes with the query-first `eventual`
-- maintenance policy. That policy is intended for large RAG / AI knowledge
-- base tables where foreground read/write latency matters more than immediate
-- BM25 freshness, and lets the psql_bm25s worker converge maintenance later.
--
-- `CREATE INDEX CONCURRENTLY` cannot run inside an explicit transaction.
--
-- Run from repo root:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
--       -f scripts/rebuild_core_bm25s_indexes.sql

\timing on

CREATE EXTENSION IF NOT EXISTS psql_bm25s;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Legacy / obsolete arXiv BM25 index names.
DROP INDEX CONCURRENTLY IF EXISTS commons.data_arxiv_title_abstract_index_bm25;
DROP INDEX CONCURRENTLY IF EXISTS commons.data_arxiv_title_abstract_introduction_index_bm25;
DROP INDEX CONCURRENTLY IF EXISTS commons.data_arxiv_sections_introduction_text_index_bm25;

-- arXiv main text fields.
\echo 'Creating commons.data_arxiv title BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__title__bm25_idx
ON commons.data_arxiv
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(title, '')) <> '';

\echo 'Creating commons.data_arxiv abstract BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__abstract__bm25_idx
ON commons.data_arxiv
USING psql_bm25s (abstract)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(abstract, '')) <> '';

\echo 'Creating commons.data_arxiv introduction BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__introduction__bm25_idx
ON commons.data_arxiv
USING psql_bm25s (introduction)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(introduction, '')) <> '';

\echo 'Creating commons.data_arxiv organizations trigram index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__organizations__trgm_idx
ON commons.data_arxiv
USING gin (organizations gin_trgm_ops);

-- PubMed main text fields.
\echo 'Creating commons.data_pubmed title BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__title__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(title, '')) <> '';

\echo 'Creating commons.data_pubmed abstract BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__abstract__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (abstract)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(abstract, '')) <> '';

\echo 'Creating commons.data_pubmed introduction BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__introduction__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (introduction)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(introduction, '')) <> '';

-- California policy document-level text fields.
\echo 'Creating commons.data_policy_ca title BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__title__bm25_idx
ON commons.data_policy_ca
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(title, '')) <> '';

\echo 'Creating commons.data_policy_ca description BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__description__bm25_idx
ON commons.data_policy_ca
USING psql_bm25s (description)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(description, '')) <> '';

-- Do not build a scalar BM25 index directly on data_policy_ca.text_content.
-- On the current dataset this fails with:
--   invalid memory alloc request size 1143276056
-- Full-text policy retrieval should use data_policy_ca_chunks.content instead.

-- Chunk text fields.
\echo 'Creating commons.data_policy_ca_chunks content BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca_chunks__content__bm25_idx
ON commons.data_policy_ca_chunks
USING psql_bm25s (content)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(content, '')) <> '';

\echo 'Creating commons.sys_chunks content BM25 index'
CREATE INDEX CONCURRENTLY IF NOT EXISTS sys_chunks__content__bm25_idx
ON commons.sys_chunks
USING psql_bm25s (content)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE btrim(COALESCE(content, '')) <> '';

-- Verification
SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE (schemaname, indexname) IN (
    ('commons', 'data_arxiv__title__bm25_idx'),
    ('commons', 'data_arxiv__abstract__bm25_idx'),
    ('commons', 'data_arxiv__introduction__bm25_idx'),
    ('commons', 'data_arxiv__organizations__trgm_idx'),
    ('commons', 'data_pubmed__title__bm25_idx'),
    ('commons', 'data_pubmed__abstract__bm25_idx'),
    ('commons', 'data_pubmed__introduction__bm25_idx'),
    ('commons', 'data_policy_ca__title__bm25_idx'),
    ('commons', 'data_policy_ca__description__bm25_idx'),
    ('commons', 'data_policy_ca_chunks__content__bm25_idx'),
    ('commons', 'sys_chunks__content__bm25_idx')
)
ORDER BY schemaname, tablename, indexname;
