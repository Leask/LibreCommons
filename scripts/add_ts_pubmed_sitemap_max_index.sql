-- Add the indexes needed by sitemap range queries on PubMed.
-- Usage:
--   psql "$DATABASE_URL" \
--     -f scripts/add_ts_pubmed_sitemap_max_index.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__publish_date__idx
ON commons.data_pubmed (publish_date);

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__publish_date__pmcid__include_updated_at__idx
ON commons.data_pubmed (publish_date, pmcid)
INCLUDE (updated_at)
WHERE publish_date > 0;

ANALYZE commons.data_pubmed;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_pubmed'
  AND indexname IN (
      'data_pubmed__publish_date__idx',
      'data_pubmed__publish_date__pmcid__include_updated_at__idx'
  )
ORDER BY indexname;
