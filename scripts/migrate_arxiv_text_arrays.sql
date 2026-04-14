-- Convert arXiv string-list JSONB columns to native PostgreSQL text arrays.
--
-- Run from repo root:
--   psql "$DATABASE_URL" -f scripts/migrate_arxiv_text_arrays.sql

BEGIN;

CREATE OR REPLACE FUNCTION pg_temp.jsonb_text_array_clean(value jsonb)
RETURNS text[]
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT COALESCE(array_agg(item), ARRAY[]::text[])
    FROM jsonb_array_elements_text(COALESCE(value, '[]'::jsonb)) AS item
    WHERE btrim(item) <> ''
$$;

DO $$
DECLARE
    submitter_type TEXT;
    authors_type TEXT;
BEGIN
    SELECT udt_name INTO submitter_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'submitter';

    SELECT udt_name INTO authors_type
    FROM information_schema.columns
    WHERE table_schema = 'public'
    AND table_name = 'arxiv'
    AND column_name = 'authors';

    IF submitter_type = 'jsonb' AND authors_type = 'jsonb' THEN
        ALTER TABLE public.arxiv
            ALTER COLUMN submitter DROP DEFAULT,
            ALTER COLUMN authors DROP DEFAULT;

        ALTER TABLE public.arxiv
            ALTER COLUMN submitter TYPE text[]
                USING pg_temp.jsonb_text_array_clean(submitter),
            ALTER COLUMN submitter SET DEFAULT ARRAY[]::text[],
            ALTER COLUMN authors TYPE text[]
                USING pg_temp.jsonb_text_array_clean(authors),
            ALTER COLUMN authors SET DEFAULT ARRAY[]::text[];

        ALTER TABLE public.arxiv
            ALTER COLUMN submitter SET NOT NULL,
            ALTER COLUMN authors SET NOT NULL;
    ELSIF submitter_type <> '_text' OR authors_type <> '_text' THEN
        RAISE EXCEPTION
            'Unexpected arxiv submitter/authors types: submitter=%, authors=%',
            submitter_type,
            authors_type;
    END IF;
END $$;

COMMIT;

ANALYZE public.arxiv;

-- Verification
SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
AND table_name = 'arxiv'
AND column_name IN ('submitter', 'authors')
ORDER BY column_name;
