-- Add index for sitemap MAX(updated_at) + PMCID range queries on PubMed table.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_ts_pubmed_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_include_updated_at__idx
ON commons.data_pubmed (pmcid)
INCLUDE (updated_at)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix1_updated_at_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 1)),
    updated_at DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix2_updated_at_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 2)),
    updated_at DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix3_updated_at_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 3)),
    updated_at DESC
)
WHERE stage > 0;

ANALYZE commons.data_pubmed;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_pubmed'
  AND indexname = 'data_pubmed__stage_pmcid_include_updated_at__idx';
