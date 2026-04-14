-- Rebuild the core service BM25 indexes on psql_bm25s.
--
-- This script covers the indexes currently expected by api
-- on the performance branch:
-- - arXiv title / abstract / introduction
-- - arXiv organization fuzzy filtering
-- - PubMed title / abstract / introduction
-- - policy_ca chunk content
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/rebuild_core_bm25s_indexes.sql

BEGIN;

CREATE EXTENSION IF NOT EXISTS psql_bm25s;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- arXiv
DROP INDEX IF EXISTS public.arxiv_title_abstract_index_bm25;
DROP INDEX IF EXISTS public.arxiv_title_abstract_introduction_index_bm25;
DROP INDEX IF EXISTS public.arxiv_title_index_bm25;
DROP INDEX IF EXISTS public.arxiv_abstract_index_bm25;
DROP INDEX IF EXISTS public.arxiv_introduction_index_bm25;
DROP INDEX IF EXISTS public.arxiv_sections_introduction_text_index_bm25;
DROP INDEX IF EXISTS public.arxiv_organizations_index;
DROP INDEX IF EXISTS public.arxiv_organizations_index_text;

CREATE INDEX arxiv_title_index_bm25
ON public.arxiv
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

CREATE INDEX arxiv_abstract_index_bm25
ON public.arxiv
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

CREATE INDEX arxiv_introduction_index_bm25
ON public.arxiv
USING psql_bm25s (
    (
        psql_bm25s_tokenize_text(
            COALESCE(introduction, ''),
            true,
            NULL,
            false,
            true
        )
    )
)
WHERE btrim(COALESCE(introduction, '')) <> '';

CREATE INDEX IF NOT EXISTS arxiv_organizations_trgm_idx
ON public.arxiv
USING gin (organizations gin_trgm_ops);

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
    ('public', 'arxiv_title_index_bm25'),
    ('public', 'arxiv_abstract_index_bm25'),
    ('public', 'arxiv_introduction_index_bm25'),
    ('public', 'arxiv_organizations_trgm_idx'),
    ('pubmed', 'ts_pubmed_articles_title_bm25_idx'),
    ('pubmed', 'ts_pubmed_article_abstracts_bm25_idx'),
    ('pubmed', 'ts_pubmed_article_introductions_bm25_idx'),
    ('sage_us_ca', 'chunk_bm25_idx')
)
ORDER BY schemaname, indexname;
