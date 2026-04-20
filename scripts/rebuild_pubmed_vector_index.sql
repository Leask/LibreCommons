-- Rebuild the PubMed/PMC article-level vector index on commons.data_pubmed.
--
-- `CREATE INDEX CONCURRENTLY` cannot run inside an explicit transaction.
--
-- Run from repo root:
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
--       -f scripts/rebuild_pubmed_vector_index.sql

\timing on

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS vchord CASCADE;

DROP INDEX CONCURRENTLY IF EXISTS commons.data_pubmed__vector__vchord_idx;

CREATE INDEX CONCURRENTLY data_pubmed__vector__vchord_idx
ON commons.data_pubmed
USING vchordrq (vector halfvec_l2_ops)
WITH (options = $$
    residual_quantization = true
    [build.internal]
    lists = [15000]
    build_threads = 4
    spherical_centroids = false
$$)
WHERE vector IS NOT NULL;

SELECT
    schemaname,
    tablename,
    indexname,
    indexdef
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_pubmed'
  AND indexname = 'data_pubmed__vector__vchord_idx';
