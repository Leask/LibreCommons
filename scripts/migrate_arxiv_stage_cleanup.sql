-- Simplify arxiv status tracking to the stage column.
--
-- Stage semantics:
-- -1: processing failed before a stable parsed state.
--  0: fetched metadata row, pending parse/postprocess.
--  1: parsed/postprocessed and eligible for text retrieval/publication.
--  2: embedding completed; vector retrieval can use the document too.

BEGIN;

DROP INDEX IF EXISTS public.arxiv_summary_index;
DROP INDEX IF EXISTS public.arxiv_validated_index;
DROP INDEX IF EXISTS public.idx_arxiv_created_at;
DROP INDEX IF EXISTS public.idx_arxiv_priority;
DROP INDEX IF EXISTS public.idx_arxiv_ready;
DROP INDEX IF EXISTS public.idx_arxiv_status;
DROP INDEX IF EXISTS public.idx_arxiv_stage;
DROP INDEX IF EXISTS public.idx_arxiv_stage_id_inc_updated_at;

UPDATE public.arxiv
SET stage = 0
WHERE stage IS NULL;

UPDATE public.arxiv
SET stage = 2
WHERE vector IS NOT NULL
  AND stage = 1;

ALTER TABLE public.arxiv
    ALTER COLUMN stage SET DEFAULT 0,
    ALTER COLUMN stage SET NOT NULL;

ALTER TABLE public.arxiv
    DROP CONSTRAINT IF EXISTS arxiv_stage_valid;

ALTER TABLE public.arxiv
    ADD CONSTRAINT arxiv_stage_valid
    CHECK (stage IN (-1, 0, 1, 2));

COMMENT ON COLUMN public.arxiv.stage IS
    'Document processing stage: -1 failed before stable parse; 0 fetched metadata pending parse/postprocess; 1 parsed/postprocessed and text-searchable; 2 embedding completed and vector-searchable.';

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS created_at,
    DROP COLUMN IF EXISTS processing_status,
    DROP COLUMN IF EXISTS priority,
    DROP COLUMN IF EXISTS validated,
    DROP COLUMN IF EXISTS summary,
    DROP COLUMN IF EXISTS arxiv_dl_status,
    DROP COLUMN IF EXISTS ready;

CREATE INDEX idx_arxiv_stage
ON public.arxiv (stage);

CREATE INDEX idx_arxiv_stage_id_inc_updated_at
ON public.arxiv (id)
INCLUDE (updated_at)
WHERE stage > 0;

ANALYZE public.arxiv;

COMMIT;

DROP TYPE IF EXISTS public.dl_status;
