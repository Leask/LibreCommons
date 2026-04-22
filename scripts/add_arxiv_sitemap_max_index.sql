-- Add indexes for arXiv sitemap queries.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_arxiv_sitemap_max_index.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__id_text_pattern__idx
ON commons.data_arxiv ((id::text) text_pattern_ops);

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__updated_at__idx
ON commons.data_arxiv (updated_at);

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__publish_date__idx
ON commons.data_arxiv (publish_date);

DROP INDEX CONCURRENTLY IF EXISTS
    commons.data_arxiv__publish_date__id__include_updated_at__idx;

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_arxiv__publish_date__id_text__include_updated_at__idx
ON commons.data_arxiv (publish_date, (id::text))
INCLUDE (updated_at)
WHERE publish_date > 0;

ANALYZE commons.data_arxiv;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_arxiv'
  AND indexname IN (
      'data_arxiv__id_text_pattern__idx',
      'data_arxiv__publish_date__idx',
      'data_arxiv__publish_date__id_text__include_updated_at__idx',
      'data_arxiv__updated_at__idx'
  )
ORDER BY indexname;
