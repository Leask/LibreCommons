-- Add the indexes needed by sitemap range queries on policy_ca.
-- Usage:
--   psql "$DATABASE_URL" \
--     -f scripts/add_policy_ca_sitemap_max_index.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__publish_date__idx
ON commons.data_policy_ca (publish_date);

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__id_include_extracted_at__idx
ON commons.data_policy_ca (id)
INCLUDE (extracted_at);

ANALYZE commons.data_policy_ca;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_policy_ca'
  AND indexname IN (
      'data_policy_ca__publish_date__idx',
      'data_policy_ca__id_include_extracted_at__idx'
  )
ORDER BY indexname;
