-- Add index for sitemap MAX(updated_at) + id-range queries on arXiv table.
-- Usage:
--   psql "$DATABASE_URL" -f services/api/scripts/add_ts_arxiv_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS idx_ts_arxiv_stage_id_inc_updated_at
ON public.ts_arxiv (id)
INCLUDE (updated_at)
WHERE stage > 0;

ANALYZE public.ts_arxiv;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename = 'ts_arxiv'
  AND indexname = 'idx_ts_arxiv_stage_id_inc_updated_at';
