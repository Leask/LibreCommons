BEGIN;

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS conclusion;

COMMIT;
