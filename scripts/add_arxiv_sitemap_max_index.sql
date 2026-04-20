-- Add indexes for arXiv sitemap prefix queries.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_arxiv_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS data_arxiv__id_text_pattern__idx
ON commons.data_arxiv ((id::text) text_pattern_ops);

CREATE INDEX IF NOT EXISTS data_arxiv__updated_at__idx
ON commons.data_arxiv (updated_at);

ANALYZE commons.data_arxiv;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_arxiv'
  AND indexname IN (
      'data_arxiv__id_text_pattern__idx',
      'data_arxiv__updated_at__idx'
  )
ORDER BY indexname;
