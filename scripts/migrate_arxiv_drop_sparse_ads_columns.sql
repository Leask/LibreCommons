BEGIN;

ALTER TABLE public.arxiv
    DROP COLUMN IF EXISTS ads_reference,
    DROP COLUMN IF EXISTS ads_author,
    DROP COLUMN IF EXISTS ads_author_norm,
    DROP COLUMN IF EXISTS ads_aff,
    DROP COLUMN IF EXISTS ads_read_count;

COMMIT;
