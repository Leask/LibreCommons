-- Add covering index for sitemap MAX(extracted_at) + uuid-range queries
-- on policy_ca doc_text table.
-- Usage:
--   psql "$DATABASE_URL" -f services/api/scripts/add_policy_ca_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS idx_sage_us_ca_doc_text_id_inc_extracted_at
ON sage_us_ca.doc_text (id)
INCLUDE (extracted_at);

ANALYZE sage_us_ca.doc_text;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'sage_us_ca'
  AND tablename = 'doc_text'
  AND indexname = 'idx_sage_us_ca_doc_text_id_inc_extracted_at';
