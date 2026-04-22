-- Simplify sys_cache key storage:
-- - drop the version prefix from logical cache keys (code change)
-- - store the key as citext for case-insensitive lookup
-- - ensure a unique btree index on query
--
-- Usage:
--   psql "$DATABASE_URL" -f scripts/migrate_sys_cache_to_citext.sql

CREATE EXTENSION IF NOT EXISTS citext;

DROP INDEX CONCURRENTLY IF EXISTS commons.sys_cache__query__uidx;

ALTER TABLE commons.sys_cache
ALTER COLUMN query TYPE public.citext
USING regexp_replace(
    query,
    '^CACHE_VERSION:[^>]+>\\s*',
    '',
    'i'
)::public.citext;

WITH ranked AS (
    SELECT
        id,
        ROW_NUMBER() OVER (
            PARTITION BY query
            ORDER BY touched_at DESC, id DESC
        ) AS row_num
    FROM commons.sys_cache
)
DELETE FROM commons.sys_cache AS cache
USING ranked
WHERE cache.id = ranked.id
  AND ranked.row_num > 1;

CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS sys_cache__query__uidx
ON commons.sys_cache (query);

CREATE INDEX CONCURRENTLY IF NOT EXISTS sys_cache__touched_at__idx
ON commons.sys_cache (touched_at);

ANALYZE commons.sys_cache;

SELECT column_name, data_type, udt_name
FROM information_schema.columns
WHERE table_schema = 'commons'
  AND table_name = 'sys_cache'
  AND column_name = 'query';

SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'sys_cache'
  AND indexname IN (
      'sys_cache__query__uidx',
      'sys_cache__touched_at__idx'
  )
ORDER BY indexname;
