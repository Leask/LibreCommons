-- Promote arxiv.paper_id to the native, case-insensitive primary key.
--
-- After this migration:
-- - arxiv.id is the native arXiv identifier, stored as citext.
-- - arxiv.hash is removed.
-- - the old bigint surrogate id and sequence are removed.

BEGIN;

CREATE EXTENSION IF NOT EXISTS citext;

DROP INDEX IF EXISTS public.idx_arxiv_stage_id_inc_updated_at;
DROP INDEX IF EXISTS public.idx_arxiv_valid_abstracts_for_embedding;
DROP INDEX IF EXISTS public.idx_arxiv_hash;

ALTER TABLE public.arxiv
    DROP CONSTRAINT IF EXISTS arxiv_pkey;

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS id;

ALTER TABLE public.arxiv
    RENAME COLUMN paper_id TO id;

UPDATE public.arxiv
SET id = lower(id::text)
WHERE id::text <> lower(id::text);

ALTER TABLE public.arxiv
    ALTER COLUMN id TYPE citext USING id::citext;

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS hash;

ALTER TABLE public.arxiv
    ADD CONSTRAINT arxiv_pkey PRIMARY KEY USING INDEX arxiv_paper_id_index;

COMMENT ON COLUMN public.arxiv.id IS
    'Native arXiv paper identifier. Stored as citext for case-insensitive lookup.';

CREATE INDEX idx_arxiv_id_text_pattern
ON public.arxiv ((id::text) text_pattern_ops);

CREATE INDEX idx_arxiv_stage_id_inc_updated_at
ON public.arxiv (id)
INCLUDE (updated_at)
WHERE stage > 0;

DROP SEQUENCE IF EXISTS public.arxiv_id_seq;

ANALYZE public.arxiv;

COMMIT;
