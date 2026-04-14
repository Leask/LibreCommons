-- Simplify arXiv metadata columns after the native-id/schema cleanup.
--
-- Changes:
--   submitter text[]        -> submitter text
--   versions text[]         -> version smallint NOT NULL DEFAULT 1
--   pub_date_year_month int -> publish_date int
--
-- `publish_date` keeps the existing YYYYMM integer semantics. It is renamed
-- because arXiv source metadata does not provide day-level precision here.
--
-- This migration intentionally avoids ALTER COLUMN TYPE on the wide arxiv
-- table. It adds replacement columns, backfills them, then swaps names with
-- short metadata-only DDL.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
        AND table_name = 'arxiv'
        AND column_name = 'version'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
        AND table_name = 'arxiv'
        AND column_name = 'versions'
    ) THEN
        RAISE EXCEPTION
            'public.arxiv already has version and no versions; migration is already applied';
    END IF;
END $$;

DROP INDEX CONCURRENTLY IF EXISTS public.arxiv_pub_date_year_month_null_index;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
        AND table_name = 'arxiv'
        AND column_name = 'pub_date_year_month'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
        AND table_name = 'arxiv'
        AND column_name = 'publish_date'
    ) THEN
        ALTER TABLE public.arxiv
            RENAME COLUMN pub_date_year_month TO publish_date;
    END IF;
END $$;

DO $$
BEGIN
    IF to_regclass('public.arxiv_pub_date_year_month') IS NOT NULL
       AND to_regclass('public.arxiv_publish_date') IS NULL THEN
        ALTER INDEX public.arxiv_pub_date_year_month
            RENAME TO arxiv_publish_date;
    END IF;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS arxiv_publish_date
    ON public.arxiv (publish_date);

ALTER TABLE public.arxiv
    ADD COLUMN IF NOT EXISTS submitter_new text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS version_new smallint NOT NULL DEFAULT 1;

CREATE OR REPLACE FUNCTION pg_temp.arxiv_infer_publish_date(value text)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
    paper_id text := btrim(COALESCE(value, ''));
    suffix text;
    yy integer;
    mm integer;
BEGIN
    IF paper_id ~ '^[0-9]{4}\.[0-9]+' THEN
        yy := substring(paper_id from 1 for 2)::integer;
        mm := substring(paper_id from 3 for 2)::integer;
        IF yy >= 7 THEN
            yy := 2000 + yy;
        ELSE
            yy := 2100 + yy;
        END IF;
    ELSIF paper_id ~ '^.+/[0-9]{7}$' THEN
        suffix := regexp_replace(paper_id, '^.*/', '');
        yy := substring(suffix from 1 for 2)::integer;
        mm := substring(suffix from 3 for 2)::integer;
        IF yy <= 7 THEN
            yy := 2000 + yy;
        ELSE
            yy := 1900 + yy;
        END IF;
    ELSE
        RETURN NULL;
    END IF;

    IF mm < 1 OR mm > 12 OR yy < 1900 OR yy > 2100 THEN
        RETURN NULL;
    END IF;
    RETURN yy * 100 + mm;
END;
$$;

UPDATE public.arxiv
SET submitter_new = COALESCE(
        NULLIF(array_to_string(submitter, ', '), ''),
        ''
    ),
    version_new = COALESCE((
        SELECT max(
            regexp_replace(btrim(item), '^[vV]', '')::integer
        )
        FROM unnest(versions) AS item
        WHERE btrim(item) ~* '^v?[0-9]+$'
        AND regexp_replace(btrim(item), '^[vV]', '')::integer
            BETWEEN 1 AND 32767
    ), 1)::smallint
WHERE submitter_new IS DISTINCT FROM COALESCE(
    NULLIF(array_to_string(submitter, ', '), ''),
    ''
)
OR version_new IS DISTINCT FROM COALESCE((
    SELECT max(
        regexp_replace(btrim(item), '^[vV]', '')::integer
    )
    FROM unnest(versions) AS item
    WHERE btrim(item) ~* '^v?[0-9]+$'
    AND regexp_replace(btrim(item), '^[vV]', '')::integer BETWEEN 1 AND 32767
), 1)::smallint;

UPDATE public.arxiv
SET publish_date = pg_temp.arxiv_infer_publish_date(id::text)
WHERE publish_date IS NULL
AND pg_temp.arxiv_infer_publish_date(id::text) IS NOT NULL;

DO $$
DECLARE
    missing_rows bigint;
    invalid_rows bigint;
BEGIN
    SELECT count(*) INTO missing_rows
    FROM public.arxiv
    WHERE publish_date IS NULL;

    IF missing_rows > 0 THEN
        RAISE EXCEPTION 'Unable to infer arxiv.publish_date for % rows',
            missing_rows;
    END IF;

    SELECT count(*) INTO invalid_rows
    FROM public.arxiv
    WHERE version_new < 1
    OR publish_date < 190001
    OR publish_date > 210012
    OR publish_date % 100 < 1
    OR publish_date % 100 > 12;

    IF invalid_rows > 0 THEN
        RAISE EXCEPTION 'Invalid migrated arxiv rows: % rows', invalid_rows;
    END IF;
END $$;

BEGIN;

ALTER TABLE public.arxiv
    DROP CONSTRAINT IF EXISTS arxiv_versions_nonempty,
    DROP CONSTRAINT IF EXISTS arxiv_versions_no_null_items,
    DROP CONSTRAINT IF EXISTS arxiv_versions_labels,
    DROP CONSTRAINT IF EXISTS arxiv_version_positive,
    DROP CONSTRAINT IF EXISTS arxiv_publish_date_valid;

ALTER TABLE public.arxiv DROP COLUMN submitter;
ALTER TABLE public.arxiv RENAME COLUMN submitter_new TO submitter;
ALTER TABLE public.arxiv DROP COLUMN versions;
ALTER TABLE public.arxiv RENAME COLUMN version_new TO version;

ALTER TABLE public.arxiv
    ADD CONSTRAINT arxiv_version_positive CHECK (version >= 1) NOT VALID,
    ADD CONSTRAINT arxiv_publish_date_valid CHECK (
        publish_date IS NOT NULL
        AND publish_date BETWEEN 190001 AND 210012
        AND publish_date % 100 BETWEEN 1 AND 12
    ) NOT VALID;

COMMIT;

ALTER TABLE public.arxiv VALIDATE CONSTRAINT arxiv_version_positive;
ALTER TABLE public.arxiv VALIDATE CONSTRAINT arxiv_publish_date_valid;

ANALYZE public.arxiv;

SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
AND table_name = 'arxiv'
AND column_name IN ('submitter', 'version', 'publish_date')
ORDER BY ordinal_position;
