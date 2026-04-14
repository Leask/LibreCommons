-- Finalize the arXiv main-table type cleanup.
--
-- Goals:
--   1. Convert remaining varchar columns to text
--   2. Make publish_date explicitly NOT NULL
--   3. Convert updated_at to timestamptz
--
-- This script is idempotent:
--   * text columns are only altered when still varchar
--   * publish_date is only tightened after a NULL guard
--   * updated_at is only converted when still timestamp without time zone
--
-- Legacy naive updated_at values are interpreted in the current database
-- timezone (America/Toronto), which matches how CURRENT_TIMESTAMP populated
-- the column historically in this environment.

BEGIN;

DO $$
DECLARE
    target_column text;
    current_type text;
BEGIN
    FOREACH target_column IN ARRAY ARRAY[
        'title',
        'comments',
        'journal_ref',
        'doi',
        'report_no',
        'origin_storage_id',
        'license',
        'abstract',
        'ads_bibcode'
    ] LOOP
        SELECT c.udt_name
        INTO current_type
        FROM information_schema.columns c
        WHERE c.table_schema = 'public'
          AND c.table_name = 'arxiv'
          AND c.column_name = target_column;

        IF current_type IS NULL THEN
            RAISE EXCEPTION 'Missing public.arxiv.% column', target_column;
        ELSIF current_type = 'varchar' THEN
            EXECUTE format(
                'ALTER TABLE public.arxiv ALTER COLUMN %I TYPE text',
                target_column
            );
        ELSIF current_type <> 'text' THEN
            RAISE EXCEPTION 'Unexpected public.arxiv.% type: %',
                target_column,
                current_type;
        END IF;
    END LOOP;
END $$;

DO $$
DECLARE
    null_rows bigint;
BEGIN
    SELECT count(*) INTO null_rows
    FROM public.arxiv
    WHERE publish_date IS NULL;

    IF null_rows > 0 THEN
        RAISE EXCEPTION 'public.arxiv.publish_date still has % NULL rows',
            null_rows;
    END IF;
END $$;

ALTER TABLE public.arxiv
    ALTER COLUMN publish_date SET NOT NULL;

DO $$
DECLARE
    current_type text;
BEGIN
    SELECT c.udt_name
    INTO current_type
    FROM information_schema.columns c
    WHERE c.table_schema = 'public'
      AND c.table_name = 'arxiv'
      AND c.column_name = 'updated_at';

    IF current_type IS NULL THEN
        RAISE EXCEPTION 'Missing public.arxiv.updated_at column';
    ELSIF current_type = 'timestamp' THEN
        EXECUTE
            'ALTER TABLE public.arxiv ' ||
            'ALTER COLUMN updated_at TYPE timestamptz ' ||
            'USING updated_at AT TIME ZONE ''America/Toronto''';
    ELSIF current_type <> 'timestamptz' THEN
        RAISE EXCEPTION 'Unexpected public.arxiv.updated_at type: %',
            current_type;
    END IF;
END $$;

ALTER TABLE public.arxiv
    ALTER COLUMN updated_at SET DEFAULT CURRENT_TIMESTAMP,
    ALTER COLUMN updated_at SET NOT NULL;

CREATE OR REPLACE FUNCTION public.touch_arxiv_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_touch_arxiv_updated_at ON public.arxiv;

CREATE TRIGGER trg_touch_arxiv_updated_at
BEFORE UPDATE ON public.arxiv
FOR EACH ROW
EXECUTE FUNCTION public.touch_arxiv_updated_at();

ANALYZE public.arxiv;

SELECT column_name, data_type, udt_name, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'arxiv'
  AND column_name IN (
      'title',
      'comments',
      'journal_ref',
      'doi',
      'report_no',
      'origin_storage_id',
      'license',
      'abstract',
      'ads_bibcode',
      'publish_date',
      'updated_at'
  )
ORDER BY ordinal_position;

COMMIT;
