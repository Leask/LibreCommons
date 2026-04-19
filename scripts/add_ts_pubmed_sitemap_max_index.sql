-- Add index for sitemap MAX(ingest_ts) + PMCID range queries on PubMed table.
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_ts_pubmed_sitemap_max_index.sql

BEGIN;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_include_ingest_ts__idx
ON commons.data_pubmed (pmcid)
INCLUDE (ingest_ts)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix1_ingest_ts_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 1)),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix2_ingest_ts_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 2)),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX IF NOT EXISTS data_pubmed__stage_pmcid_prefix3_ingest_ts_desc__idx
ON commons.data_pubmed (
    (SUBSTRING(pmcid::text FROM 1 FOR 3)),
    ingest_ts DESC
)
WHERE stage > 0;

ANALYZE commons.data_pubmed;

COMMIT;

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_pubmed'
  AND indexname = 'data_pubmed__stage_pmcid_include_ingest_ts__idx';
