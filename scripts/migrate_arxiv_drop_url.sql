BEGIN;

DROP INDEX IF EXISTS public.arxiv_url_index;

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS url;

COMMIT;
