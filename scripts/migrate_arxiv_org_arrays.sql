-- Normalize arXiv organization ID arrays and remove obsolete workflow columns.
--
-- This migration replaces:
--   orgs_ror jsonb
--   orgs_nk jsonb
--
-- with:
--   orgs_ror text[] NOT NULL DEFAULT ARRAY[]::text[]
--   orgs_nk text[] NOT NULL DEFAULT ARRAY[]::text[]
--
-- It also removes obsolete columns:
--   processing_started_at
--   processing_node_id
--   converted3
--
-- The document_organizations relationship table must be dumped before it is
-- dropped. The production cleanup used:
--   /Volumes/Calf/document_organizations_20260413_192920.dump
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/migrate_arxiv_org_arrays.sql

\set ON_ERROR_STOP on

CREATE OR REPLACE FUNCTION pg_temp.jsonb_text_array_distinct(value jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT COALESCE(
        array_agg(DISTINCT item ORDER BY item),
        ARRAY[]::text[]
    )
    FROM jsonb_array_elements_text(COALESCE(value, '[]'::jsonb)) AS item
    WHERE btrim(item) <> ''
$$;

DO $$
DECLARE
    orgs_ror_type text;
    orgs_nk_type text;
    bad_rows bigint;
    bad_items bigint;
BEGIN
    SELECT udt_name INTO orgs_ror_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'orgs_ror';

    SELECT udt_name INTO orgs_nk_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'orgs_nk';

    IF orgs_ror_type = '_text' AND orgs_nk_type = '_text' THEN
        RAISE NOTICE 'public.arxiv org arrays are already text[]; skipping.';
    ELSIF orgs_ror_type <> 'jsonb' OR orgs_nk_type <> 'jsonb' THEN
        RAISE EXCEPTION
            'Unexpected org array types: orgs_ror=%, orgs_nk=%',
            orgs_ror_type,
            orgs_nk_type;
    ELSE
        SELECT count(*) INTO bad_rows
        FROM public.arxiv
        WHERE jsonb_typeof(orgs_ror) <> 'array'
        OR jsonb_typeof(orgs_nk) <> 'array';

        IF bad_rows <> 0 THEN
            RAISE EXCEPTION
                'Unexpected arxiv org JSONB row shapes: %',
                bad_rows;
        END IF;

        SELECT count(*) INTO bad_items
        FROM (
            SELECT item
            FROM public.arxiv AS a
            CROSS JOIN LATERAL jsonb_array_elements(a.orgs_ror) AS item
            WHERE jsonb_typeof(item) <> 'string'
            UNION ALL
            SELECT item
            FROM public.arxiv AS a
            CROSS JOIN LATERAL jsonb_array_elements(a.orgs_nk) AS item
            WHERE jsonb_typeof(item) <> 'string'
        ) AS invalid_items;

        IF bad_items <> 0 THEN
            RAISE EXCEPTION
                'Unexpected non-string arxiv org array items: %',
                bad_items;
        END IF;

        DROP INDEX IF EXISTS public.idx_arxiv_orgs_ror_gin;
        DROP INDEX IF EXISTS public.idx_arxiv_orgs_nk_gin;

        ALTER TABLE public.arxiv
        ALTER COLUMN orgs_ror DROP DEFAULT,
        ALTER COLUMN orgs_nk DROP DEFAULT;

        ALTER TABLE public.arxiv
        ALTER COLUMN orgs_ror TYPE text[]
            USING pg_temp.jsonb_text_array_distinct(orgs_ror),
        ALTER COLUMN orgs_nk TYPE text[]
            USING pg_temp.jsonb_text_array_distinct(orgs_nk);

        ALTER TABLE public.arxiv
        ALTER COLUMN orgs_ror SET DEFAULT ARRAY[]::text[],
        ALTER COLUMN orgs_nk SET DEFAULT ARRAY[]::text[],
        ALTER COLUMN orgs_ror SET NOT NULL,
        ALTER COLUMN orgs_nk SET NOT NULL;
    END IF;

    ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS processing_started_at,
    DROP COLUMN IF EXISTS processing_node_id,
    DROP COLUMN IF EXISTS converted3;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_orgs_ror_no_null_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_orgs_ror_no_null_items
        CHECK (array_position(orgs_ror, NULL) IS NULL)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_orgs_nk_no_null_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_orgs_nk_no_null_items
        CHECK (array_position(orgs_nk, NULL) IS NULL)
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_orgs_ror_no_blank_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_orgs_ror_no_blank_items
        CHECK (
            array_position(orgs_ror, '') IS NULL
            AND array_to_string(orgs_ror, '') !~ '\s'
        )
        NOT VALID;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'public.arxiv'::regclass
        AND conname = 'arxiv_orgs_nk_no_blank_items'
    ) THEN
        ALTER TABLE public.arxiv
        ADD CONSTRAINT arxiv_orgs_nk_no_blank_items
        CHECK (
            array_position(orgs_nk, '') IS NULL
            AND array_to_string(orgs_nk, '') !~ '\s'
        )
        NOT VALID;
    END IF;
END $$;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_orgs_ror_no_null_items;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_orgs_nk_no_null_items;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_orgs_ror_no_blank_items;

ALTER TABLE public.arxiv
VALIDATE CONSTRAINT arxiv_orgs_nk_no_blank_items;

DROP TABLE IF EXISTS public.document_organizations;

ANALYZE public.arxiv;

SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
AND table_name = 'arxiv'
AND column_name IN (
    'orgs_ror',
    'orgs_nk',
    'processing_started_at',
    'processing_node_id',
    'converted3'
)
ORDER BY ordinal_position;
