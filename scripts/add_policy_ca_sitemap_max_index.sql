-- Add covering index for sitemap MAX(extracted_at) + uuid-range queries
-- on the merged policy_ca document table.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_policy_ca_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS data_policy_ca__id_include_extracted_at__idx
ON commons.data_policy_ca (id)
INCLUDE (extracted_at);

ANALYZE commons.data_policy_ca;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_policy_ca'
  AND indexname = 'data_policy_ca__id_include_extracted_at__idx';
