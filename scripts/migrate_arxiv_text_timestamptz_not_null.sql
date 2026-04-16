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
--   * updated_at is backfilled in sharded batches and can be resumed
--
-- Legacy naive updated_at values are interpreted in the current database
-- timezone (America/Toronto), which matches how CURRENT_TIMESTAMP populated
-- the column historically in this environment.

BEGIN;

-- Rebuild these after the schema changes. Keeping them in place forces a very
-- expensive BM25 rebuild while the wide table is being rewritten.
DROP INDEX IF EXISTS public.arxiv_title_index_bm25;
DROP INDEX IF EXISTS public.arxiv_abstract_index_bm25;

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

ALTER TABLE public.arxiv
    ALTER COLUMN comments SET DEFAULT ''::text,
    ALTER COLUMN journal_ref SET DEFAULT ''::text,
    ALTER COLUMN doi SET DEFAULT ''::text,
    ALTER COLUMN report_no SET DEFAULT ''::text,
    ALTER COLUMN origin_storage_id SET DEFAULT ''::text,
    ALTER COLUMN license SET DEFAULT ''::text,
    ALTER COLUMN abstract SET DEFAULT ''::text;

ALTER TABLE public.arxiv
    ADD COLUMN IF NOT EXISTS updated_at_new timestamptz;

CREATE OR REPLACE PROCEDURE public.backfill_arxiv_updated_at(
    bucket integer,
    bucket_count integer,
    batch_size integer DEFAULT 50000
)
LANGUAGE plpgsql
AS $$
DECLARE
    batch_rows integer;
BEGIN
    LOOP
        WITH batch AS (
            SELECT ctid
            FROM public.arxiv
            WHERE updated_at_new IS NULL
              AND mod(abs(hashtext(id::text)::bigint), bucket_count) = bucket
            LIMIT batch_size
        )
        UPDATE public.arxiv a
        SET updated_at_new = a.updated_at AT TIME ZONE 'America/Toronto'
        FROM batch
        WHERE a.ctid = batch.ctid;

        GET DIAGNOSTICS batch_rows = ROW_COUNT;
        COMMIT;

        EXIT WHEN batch_rows = 0;
    END LOOP;
END;
$$;

COMMIT;

-- Run four top-level CALLs in parallel so the batch backfill finishes in a
-- reasonable wall-clock window:
--   CALL public.backfill_arxiv_updated_at(0, 4, 50000);
--   CALL public.backfill_arxiv_updated_at(1, 4, 50000);
--   CALL public.backfill_arxiv_updated_at(2, 4, 50000);
--   CALL public.backfill_arxiv_updated_at(3, 4, 50000);

BEGIN;

DO $$
DECLARE
    missing_rows bigint;
BEGIN
    SELECT count(*) INTO missing_rows
    FROM public.arxiv
    WHERE updated_at_new IS NULL;

    IF missing_rows > 0 THEN
        RAISE EXCEPTION 'public.arxiv.updated_at_new still has % NULL rows',
            missing_rows;
    END IF;
END $$;

ALTER TABLE public.arxiv
    DROP COLUMN updated_at;

ALTER TABLE public.arxiv
    RENAME COLUMN updated_at_new TO updated_at;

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

DROP PROCEDURE IF EXISTS public.backfill_arxiv_updated_at(integer);
DROP PROCEDURE IF EXISTS public.backfill_arxiv_updated_at(integer, integer, integer);

CREATE INDEX IF NOT EXISTS idx_arxiv_stage_id_inc_updated_at
    ON public.arxiv (id)
    INCLUDE (updated_at)
    WHERE stage > 0;

CREATE INDEX IF NOT EXISTS arxiv_title_index_bm25
    ON public.arxiv USING psql_bm25s (
        psql_bm25s_tokenize_text(
            COALESCE(title, ''::text),
            true,
            NULL::text[],
            false,
            true
        )
    )
    WITH (consistency=eventual)
    WHERE btrim(COALESCE(title, ''::text)) <> ''::text;

CREATE INDEX IF NOT EXISTS arxiv_abstract_index_bm25
    ON public.arxiv USING psql_bm25s (
        psql_bm25s_tokenize_text(
            COALESCE(abstract, ''::text),
            true,
            NULL::text[],
            false,
            true
        )
    )
    WITH (consistency=eventual)
    WHERE btrim(COALESCE(abstract, ''::text)) <> ''::text;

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
