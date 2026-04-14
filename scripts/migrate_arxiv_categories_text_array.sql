-- Normalize arXiv categories into one native PostgreSQL text[] column.
--
-- This migration replaces:
--   categories jsonb
--   categories_flat text[]
--
-- with:
--   categories text[] NOT NULL DEFAULT ARRAY[]::text[]
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/migrate_arxiv_categories_text_array.sql
--
-- The ALTER TYPE step rewrites public.arxiv. Run during a maintenance
-- window for production-sized databases.

\set ON_ERROR_STOP on

CREATE OR REPLACE FUNCTION pg_temp.arxiv_categories_to_text_array(value jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
AS $$
    WITH raw_categories AS (
        SELECT raw.raw_category, raw.raw_ord
        FROM (
            SELECT CASE
                WHEN value IS NULL THEN ARRAY[]::text[]
                WHEN jsonb_typeof(value) = 'array' THEN ARRAY(
                    SELECT jsonb_array_elements_text(value)
                )
                WHEN jsonb_typeof(value) = 'string' THEN ARRAY[value #>> '{}']
                ELSE ARRAY[]::text[]
            END AS values
        ) AS source,
        LATERAL unnest(source.values)
            WITH ORDINALITY AS raw(raw_category, raw_ord)
    ),
    split_categories AS (
        SELECT btrim(split.category) AS category, raw_ord, split_ord
        FROM raw_categories,
        LATERAL regexp_split_to_table(raw_category, '\s+')
            WITH ORDINALITY AS split(category, split_ord)
    ),
    normalized_categories AS (
        SELECT DISTINCT ON (lower(category))
            category,
            lower(category) AS category_key
        FROM split_categories
        WHERE category <> ''
        ORDER BY lower(category), raw_ord, split_ord
    )
    SELECT COALESCE(
        array_agg(category ORDER BY category_key),
        ARRAY[]::text[]
    )
    FROM normalized_categories
$$;

DO $$
DECLARE
    categories_type text;
    bad_rows bigint;
    bad_items bigint;
BEGIN
    SELECT udt_name INTO categories_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'categories';

    IF categories_type = '_text' THEN
        RAISE NOTICE 'public.arxiv.categories is already text[]; skipping.';
        RETURN;
    END IF;

    IF categories_type <> 'jsonb' THEN
        RAISE EXCEPTION
            'Unexpected public.arxiv.categories type: %',
            categories_type;
    END IF;

    SELECT count(*) INTO bad_rows
    FROM public.arxiv
    WHERE jsonb_typeof(categories) NOT IN ('array', 'string');

    IF bad_rows <> 0 THEN
        RAISE EXCEPTION
            'Unexpected arxiv.categories JSONB row shapes: %',
            bad_rows;
    END IF;

    SELECT count(*) INTO bad_items
    FROM public.arxiv AS a
    CROSS JOIN LATERAL jsonb_array_elements(a.categories) AS item
    WHERE jsonb_typeof(a.categories) = 'array'
    AND jsonb_typeof(item) <> 'string';

    IF bad_items <> 0 THEN
        RAISE EXCEPTION
            'Unexpected non-string arxiv.categories array items: %',
            bad_items;
    END IF;

    DROP INDEX IF EXISTS public.idx_arxiv_categories_flat_gin;
    DROP INDEX IF EXISTS public.idx_arxiv_categories_gin;

    -- Remove a leftover staging column if a previous staged migration attempt
    -- was interrupted before the final swap.
    ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS categories_text;

    ALTER TABLE public.arxiv
    ALTER COLUMN categories DROP DEFAULT;

    -- Prefer existing categories_flat values where available because they
    -- already contain the canonical split category list. Fall back to
    -- normalizing the mixed-shape JSONB source for rows where categories_flat
    -- is missing.
    ALTER TABLE public.arxiv
    ALTER COLUMN categories TYPE text[]
    USING COALESCE(
        NULLIF(categories_flat, ARRAY[]::text[]),
        pg_temp.arxiv_categories_to_text_array(categories)
    );

    ALTER TABLE public.arxiv
    ALTER COLUMN categories SET DEFAULT ARRAY[]::text[],
    ALTER COLUMN categories SET NOT NULL;

    ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS categories_flat;
END $$;

DROP INDEX CONCURRENTLY IF EXISTS public.idx_arxiv_categories_gin;

CREATE INDEX CONCURRENTLY idx_arxiv_categories_gin
ON public.arxiv
USING gin (categories)
WHERE cardinality(categories) > 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_categories_nonempty'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_categories_nonempty
        CHECK (cardinality(categories) > 0)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_categories_no_null_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_categories_no_null_items
        CHECK (array_position(categories, NULL) IS NULL)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_categories_no_blank_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_categories_no_blank_items
        CHECK (
            array_position(categories, '') IS NULL
            AND array_to_string(categories, '') !~ '\s'
        )
        NOT VALID;
    END IF;
END $$;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_categories_nonempty;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_categories_no_null_items;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_categories_no_blank_items;

ANALYZE public.arxiv;

SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
AND table_name = 'arxiv'
AND column_name LIKE '%categor%'
ORDER BY ordinal_position;

SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public'
AND tablename = 'arxiv'
AND indexdef ILIKE '%categor%'
ORDER BY indexname;

SELECT count(*) AS total,
       count(*) FILTER (WHERE categories IS NULL) AS null_rows,
       count(*) FILTER (WHERE categories = ARRAY[]::text[]) AS empty_rows
FROM public.arxiv;

SELECT count(*) AS invalid_items
FROM public.arxiv
CROSS JOIN LATERAL unnest(categories) AS category
WHERE category = ''
OR category ~ '\s';
