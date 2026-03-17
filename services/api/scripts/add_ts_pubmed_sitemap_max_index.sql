-- Add index for sitemap MAX(ingest_ts) + id-range queries on PubMed table.
-- Usage:
--   psql "$DATABASE_URL" -f services/api/scripts/add_ts_pubmed_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts
ON pubmed.ts_pubmed_articles (article_id)
INCLUDE (ingest_ts)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc
ON pubmed.ts_pubmed_articles (
    (SUBSTRING(CAST(article_id AS text) FROM 1 FOR 1)),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc
ON pubmed.ts_pubmed_articles (
    (SUBSTRING(CAST(article_id AS text) FROM 1 FOR 2)),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc
ON pubmed.ts_pubmed_articles (
    (SUBSTRING(CAST(article_id AS text) FROM 1 FOR 3)),
    ingest_ts DESC
)
WHERE stage > 0;

ANALYZE pubmed.ts_pubmed_articles;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'pubmed'
  AND tablename = 'ts_pubmed_articles'
  AND indexname = 'idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts';
