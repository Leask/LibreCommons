-- Migrate all active commons vector columns from halfvec/vector storage to
-- VectorChord rabitq8(256), then rebuild the matching vchordrq indexes.
--
-- This script intentionally does not run inside an explicit transaction:
-- DROP/CREATE INDEX CONCURRENTLY require autocommit execution.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS vchord CASCADE;

DROP INDEX CONCURRENTLY IF EXISTS commons.data_arxiv__vector__vchord_idx;
DROP INDEX CONCURRENTLY IF EXISTS commons.data_pubmed__vector__vchord_idx;
DROP INDEX CONCURRENTLY IF EXISTS
    commons.data_policy_ca_chunks__vector__vchord_idx;
DROP INDEX CONCURRENTLY IF EXISTS commons.sys_chunks__vector__vchord_idx;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO current_type
    FROM pg_attribute AS a
    WHERE a.attrelid = 'commons.data_arxiv'::regclass
      AND a.attname = 'vector'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF current_type IS DISTINCT FROM 'rabitq8(256)' THEN
        ALTER TABLE commons.data_arxiv
        ALTER COLUMN vector TYPE rabitq8(256)
        USING CASE
            WHEN vector IS NULL THEN NULL
            ELSE quantize_to_rabitq8(vector)
        END;
    END IF;
END $$;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO current_type
    FROM pg_attribute AS a
    WHERE a.attrelid = 'commons.data_pubmed'::regclass
      AND a.attname = 'vector'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF current_type IS DISTINCT FROM 'rabitq8(256)' THEN
        ALTER TABLE commons.data_pubmed
        ALTER COLUMN vector TYPE rabitq8(256)
        USING CASE
            WHEN vector IS NULL THEN NULL
            ELSE quantize_to_rabitq8(vector)
        END;
    END IF;
END $$;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO current_type
    FROM pg_attribute AS a
    WHERE a.attrelid = 'commons.data_policy_ca_chunks'::regclass
      AND a.attname = 'vector'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF current_type IS DISTINCT FROM 'rabitq8(256)' THEN
        ALTER TABLE commons.data_policy_ca_chunks
        ALTER COLUMN vector TYPE rabitq8(256)
        USING quantize_to_rabitq8(vector);
    END IF;
END $$;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO current_type
    FROM pg_attribute AS a
    WHERE a.attrelid =
        'commons.data_policy_ca_chunks_reordered_exp'::regclass
      AND a.attname = 'vector'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF current_type IS DISTINCT FROM 'rabitq8(256)' THEN
        ALTER TABLE commons.data_policy_ca_chunks_reordered_exp
        ALTER COLUMN vector TYPE rabitq8(256)
        USING quantize_to_rabitq8(vector);
    END IF;
END $$;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO current_type
    FROM pg_attribute AS a
    WHERE a.attrelid = 'commons.sys_chunks'::regclass
      AND a.attname = 'vector'
      AND a.attnum > 0
      AND NOT a.attisdropped;

    IF current_type IS DISTINCT FROM 'rabitq8(256)' THEN
        ALTER TABLE commons.sys_chunks
        ALTER COLUMN vector TYPE rabitq8(256)
        USING quantize_to_rabitq8(vector);
    END IF;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__vector__vchord_idx
ON commons.data_arxiv
USING vchordrq (vector rabitq8_l2_ops)
WITH (options = $$
    [build.internal]
    lists = [8000]
    build_threads = 4
    spherical_centroids = false
$$, probes = '1024')
WHERE vector IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__vector__vchord_idx
ON commons.data_pubmed
USING vchordrq (vector rabitq8_l2_ops)
WITH (options = $$
    [build.internal]
    lists = [15000]
    build_threads = 4
    spherical_centroids = false
$$, probes = '1024')
WHERE vector IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_ca_chunks__vector__vchord_idx
ON commons.data_policy_ca_chunks
USING vchordrq (vector rabitq8_l2_ops)
WITH (options = $$
    [build.internal]
    lists = [9000]
    build_threads = 4
    spherical_centroids = false
$$, probes = '256');

CREATE INDEX CONCURRENTLY IF NOT EXISTS sys_chunks__vector__vchord_idx
ON commons.sys_chunks
USING vchordrq (vector rabitq8_l2_ops)
WITH (options = $$
    [build.internal]
    lists = [512]
    build_threads = 4
    spherical_centroids = false
$$, probes = '256');

ANALYZE commons.data_arxiv (vector);
ANALYZE commons.data_pubmed (vector);
ANALYZE commons.data_policy_ca_chunks (vector);
ANALYZE commons.data_policy_ca_chunks_reordered_exp (vector);
ANALYZE commons.sys_chunks (vector);

SELECT n.nspname AS schema,
    c.relname AS table_name,
    a.attname AS column_name,
    format_type(a.atttypid, a.atttypmod) AS data_type,
    a.attnotnull AS not_null
FROM pg_attribute AS a
JOIN pg_class AS c ON c.oid = a.attrelid
JOIN pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'commons'
  AND c.relkind IN ('r', 'p')
  AND a.attnum > 0
  AND NOT a.attisdropped
  AND a.attname = 'vector'
ORDER BY c.relname;

SELECT schemaname,
    tablename,
    indexname,
    indexdef
FROM pg_indexes
WHERE schemaname = 'commons'
  AND indexname IN (
    'data_arxiv__vector__vchord_idx',
    'data_pubmed__vector__vchord_idx',
    'data_policy_ca_chunks__vector__vchord_idx',
    'sys_chunks__vector__vchord_idx'
  )
ORDER BY tablename, indexname;
