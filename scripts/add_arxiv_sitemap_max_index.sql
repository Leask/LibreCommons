-- Add indexes for arXiv sitemap prefix queries.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_arxiv_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS idx_arxiv_stage_id_inc_updated_at
ON public.arxiv (id)
INCLUDE (updated_at)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS idx_arxiv_id_text_pattern
ON public.arxiv ((id::text) text_pattern_ops);

ANALYZE public.arxiv;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename = 'arxiv'
  AND indexname = 'idx_arxiv_stage_id_inc_updated_at';
