-- Rebuild the core service BM25 indexes on psql_bm25s.
--
-- This script covers the indexes currently expected by services/api
-- on the performance branch:
-- - arXiv title / abstract / introduction
-- - PubMed title / abstract / introduction
-- - policy_ca chunk content
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/rebuild_core_bm25s_indexes.sql

BEGIN;

CREATE EXTENSION IF NOT EXISTS psql_bm25s;

-- arXiv
DROP INDEX IF EXISTS public.ts_arxiv_title_abstract_index_bm25;
DROP INDEX IF EXISTS public.ts_arxiv_title_index_bm25;
DROP INDEX IF EXISTS public.ts_arxiv_abstract_index_bm25;
DROP INDEX IF EXISTS public.ts_arxiv_sections_introduction_text_index_bm25;

CREATE INDEX ts_arxiv_title_index_bm25
ON public.ts_arxiv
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

CREATE INDEX ts_arxiv_abstract_index_bm25
ON public.ts_arxiv
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(abstract, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX ts_arxiv_sections_introduction_text_index_bm25
ON public.ts_arxiv_sections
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

-- PubMed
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

CREATE INDEX ts_pubmed_article_abstracts_bm25_idx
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

CREATE INDEX ts_pubmed_article_introductions_bm25_idx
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

-- policy_ca
DROP INDEX IF EXISTS sage_us_ca.chunk_bm25_idx;

CREATE INDEX chunk_bm25_idx
ON sage_us_ca.chunk
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(content, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(content, '')) <> '';

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE (schemaname, indexname) IN (
    ('public', 'ts_arxiv_title_index_bm25'),
    ('public', 'ts_arxiv_abstract_index_bm25'),
    ('public', 'ts_arxiv_sections_introduction_text_index_bm25'),
    ('pubmed', 'ts_pubmed_articles_title_bm25_idx'),
    ('pubmed', 'ts_pubmed_article_abstracts_bm25_idx'),
    ('pubmed', 'ts_pubmed_article_introductions_bm25_idx'),
    ('sage_us_ca', 'chunk_bm25_idx')
)
ORDER BY schemaname, indexname;
