-- Make public.arxiv.updated_at represent the local row update timestamp.
--
-- The hamster/postprocess paths use direct UPDATE statements for stage,
-- introduction, vector, and supplement changes. A trigger keeps updated_at
-- correct for every UPDATE instead of relying on each call site to remember it.

BEGIN;

UPDATE public.arxiv
SET updated_at = CURRENT_TIMESTAMP
WHERE updated_at IS NULL;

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

COMMIT;

