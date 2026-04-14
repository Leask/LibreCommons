-- Normalize arXiv versions into one native PostgreSQL text[] column.
--
-- This migration replaces:
--   versions jsonb
--
-- with:
--   versions text[] NOT NULL DEFAULT ARRAY[]::text[]
--
-- Historical JSON object rows keep only the version label and intentionally
-- drop the created timestamp.
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/migrate_arxiv_versions_text_array.sql
--
-- The ALTER TYPE step rewrites public.arxiv. Run during a maintenance
-- window for production-sized databases.

\set ON_ERROR_STOP on

CREATE OR REPLACE FUNCTION pg_temp.arxiv_versions_to_text_array(value jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
AS $$
    WITH raw_versions AS (
        SELECT CASE
            WHEN jsonb_typeof(elem) = 'object' THEN elem->>'version'
            ELSE elem #>> '{}'
        END AS raw_version,
        ord
        FROM jsonb_array_elements(COALESCE(value, '[]'::jsonb))
            WITH ORDINALITY AS item(elem, ord)
    ),
    version_numbers AS (
        SELECT DISTINCT ON (version_number)
            version_number
        FROM (
            SELECT CASE
                WHEN raw_version ~* '^v?[0-9]+$'
                    THEN regexp_replace(raw_version, '^[vV]', '')::integer
                ELSE NULL
            END AS version_number,
            ord
            FROM raw_versions
        ) AS parsed
        WHERE version_number IS NOT NULL
        AND version_number > 0
        ORDER BY version_number, ord
    )
    SELECT COALESCE(
        array_agg('v' || version_number::text ORDER BY version_number),
        ARRAY['v1']::text[]
    )
    FROM version_numbers
$$;

DO $$
DECLARE
    versions_type text;
    bad_rows bigint;
    bad_items bigint;
    invalid_labels bigint;
BEGIN
    SELECT udt_name INTO versions_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'versions';

    IF versions_type = '_text' THEN
        RAISE NOTICE 'public.arxiv.versions is already text[]; skipping.';
        RETURN;
    END IF;

    IF versions_type <> 'jsonb' THEN
        RAISE EXCEPTION
            'Unexpected public.arxiv.versions type: %',
            versions_type;
    END IF;

    SELECT count(*) INTO bad_rows
    FROM public.arxiv
    WHERE jsonb_typeof(versions) <> 'array';

    IF bad_rows <> 0 THEN
        RAISE EXCEPTION
            'Unexpected arxiv.versions JSONB row shapes: %',
            bad_rows;
    END IF;

    SELECT count(*) INTO bad_items
    FROM public.arxiv AS a
    CROSS JOIN LATERAL jsonb_array_elements(a.versions) AS item
    WHERE jsonb_typeof(item) NOT IN ('object', 'string');

    IF bad_items <> 0 THEN
        RAISE EXCEPTION
            'Unexpected arxiv.versions item shapes: %',
            bad_items;
    END IF;

    SELECT count(*) INTO invalid_labels
    FROM (
        SELECT CASE
            WHEN jsonb_typeof(item) = 'object' THEN item->>'version'
            ELSE item #>> '{}'
        END AS label
        FROM public.arxiv AS a
        CROSS JOIN LATERAL jsonb_array_elements(a.versions) AS item
    ) AS labels
    WHERE label IS NULL
    OR label !~* '^v?[0-9]+$';

    IF invalid_labels <> 0 THEN
        RAISE EXCEPTION
            'Unexpected invalid arxiv.versions labels: %',
            invalid_labels;
    END IF;

    ALTER TABLE public.arxiv
    ALTER COLUMN versions DROP DEFAULT;

    ALTER TABLE public.arxiv
    ALTER COLUMN versions TYPE text[]
    USING pg_temp.arxiv_versions_to_text_array(versions);

    ALTER TABLE public.arxiv
    ALTER COLUMN versions SET DEFAULT ARRAY[]::text[],
    ALTER COLUMN versions SET NOT NULL;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_versions_nonempty'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_versions_nonempty
        CHECK (cardinality(versions) > 0)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_versions_no_null_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_versions_no_null_items
        CHECK (array_position(versions, NULL) IS NULL)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_versions_labels'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_versions_labels
        CHECK (array_to_string(versions, ',') ~ '^v[0-9]+(,v[0-9]+)*$')
        NOT VALID;
    END IF;
END $$;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_versions_nonempty;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_versions_no_null_items;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_versions_labels;

ANALYZE public.arxiv;

SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
AND table_name = 'arxiv'
AND column_name = 'versions';

SELECT conname, convalidated, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = 'public.arxiv'::regclass
AND conname LIKE 'arxiv_versions_%'
ORDER BY conname;

SELECT count(*) AS total,
       count(*) FILTER (WHERE versions IS NULL) AS null_rows,
       count(*) FILTER (WHERE cardinality(versions) = 0) AS empty_rows
FROM public.arxiv;
