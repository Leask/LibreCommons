-- Add indexes for arXiv sitemap prefix queries.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_arxiv_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS data_arxiv__stage_id_include_updated_at__idx
ON commons.data_arxiv (id)
INCLUDE (updated_at)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_arxiv__id_text_pattern__idx
ON commons.data_arxiv ((id::text) text_pattern_ops);

ANALYZE commons.data_arxiv;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_arxiv'
  AND indexname = 'data_arxiv__stage_id_include_updated_at__idx';
