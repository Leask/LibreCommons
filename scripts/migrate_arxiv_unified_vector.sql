-- Rebuild public.ts_arxiv so each paper stores a single paper-level vector
-- directly on the main table.
--
-- Migration policy:
-- 1. Create a replacement table from the current ts_arxiv payload.
-- 2. Fill the new vector column by preferring the existing abstract vector.
-- 3. Fall back to the introduction vector when the abstract vector is absent.
-- 4. Swap the rebuilt table into place.
-- 5. Recreate the original indexes and constraints, plus a main-table
--    vchordrq index on ts_arxiv.vector.
--
-- Notes:
-- - This script intentionally avoids in-place UPDATE of ts_arxiv.vector.
--   Direct halfvec backfills were observed to fail with:
--   "cannot fetch toast data without an active snapshot".
-- - The old split vector tables are left in place for rollback and audit.

BEGIN;

DROP TABLE IF EXISTS public.ts_arxiv_unified_tmp;

CREATE TABLE public.ts_arxiv_unified_tmp (
    LIKE public.ts_arxiv
    INCLUDING DEFAULTS
    INCLUDING GENERATED
    INCLUDING IDENTITY
    INCLUDING STORAGE
    INCLUDING COMMENTS
);

ALTER TABLE public.ts_arxiv_unified_tmp
ALTER COLUMN vector TYPE halfvec(256)
USING vector::halfvec(256);

INSERT INTO public.ts_arxiv_unified_tmp (
    id, paper_id, submitter, authors, title, comments, journal_ref, doi,
    report_no, categories, versions, hash, url, origin_storage_id,
    created_at, updated_at, license, abstract, processing_status,
    processing_started_at, processing_node_id, categories_flat, priority,
    validated, citation_count, ads_author, ads_author_norm, ads_aff,
    ads_reference, ads_read_count, ads_bibcode, pub_date_year_month,
    summary, orgs_ror, orgs_nk, organizations, arxiv_dl_status, ready,
    converted3, introduction, conclusion, stage, vector
)
SELECT
    t.id,
    t.paper_id,
    t.submitter,
    t.authors,
    t.title,
    t.comments,
    t.journal_ref,
    t.doi,
    t.report_no,
    t.categories,
    t.versions,
    t.hash,
    t.url,
    t.origin_storage_id,
    t.created_at,
    t.updated_at,
    t.license,
    t.abstract,
    t.processing_status,
    t.processing_started_at,
    t.processing_node_id,
    t.categories_flat,
    t.priority,
    t.validated,
    t.citation_count,
    t.ads_author,
    t.ads_author_norm,
    t.ads_aff,
    t.ads_reference,
    t.ads_read_count,
    t.ads_bibcode,
    t.pub_date_year_month,
    t.summary,
    t.orgs_ror,
    t.orgs_nk,
    t.organizations,
    t.arxiv_dl_status,
    t.ready,
    t.converted3,
    t.introduction,
    t.conclusion,
    t.stage,
    COALESCE(
        (a.vector::text)::halfvec(256),
        (s.introduction_vector::text)::halfvec(256)
    ) AS vector
FROM public.ts_arxiv AS t
LEFT JOIN public.ts_arxiv_embed_abstract_srv AS a ON t.id = a.id
LEFT JOIN public.ts_arxiv_embed_section_text_srv AS s ON t.id = s.id;

ALTER TABLE public.ts_arxiv RENAME TO ts_arxiv_vector_split_old;
ALTER TABLE public.ts_arxiv_unified_tmp RENAME TO ts_arxiv;

COMMIT;

ALTER TABLE public.ts_arxiv_vector_split_old
RENAME CONSTRAINT ts_arxiv_pkey TO ts_arxiv_pkey_old_split;

ALTER TABLE public.ts_arxiv_vector_split_old
RENAME CONSTRAINT ts_arxiv_processing_node_id_fkey
TO ts_arxiv_processing_node_id_fkey_old_split;

ALTER INDEX IF EXISTS public.idx_categories_gin
RENAME TO idx_categories_gin_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_categories_flat_gin
RENAME TO idx_ts_arxiv_categories_flat_gin_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_citation_count_not_null
RENAME TO idx_ts_arxiv_citation_count_not_null_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_created_at
RENAME TO idx_ts_arxiv_created_at_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_hash
RENAME TO idx_ts_arxiv_hash_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_orgs_nk_gin
RENAME TO idx_ts_arxiv_orgs_nk_gin_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_orgs_ror_gin
RENAME TO idx_ts_arxiv_orgs_ror_gin_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_priority
RENAME TO idx_ts_arxiv_priority_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_processing_node_id
RENAME TO idx_ts_arxiv_processing_node_id_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_ready
RENAME TO idx_ts_arxiv_ready_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_stage
RENAME TO idx_ts_arxiv_stage_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_stage_id_inc_updated_at
RENAME TO idx_ts_arxiv_stage_id_inc_updated_at_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_status
RENAME TO idx_ts_arxiv_status_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_status_started
RENAME TO idx_ts_arxiv_status_started_old_split;
ALTER INDEX IF EXISTS public.idx_ts_arxiv_valid_abstracts_for_embedding
RENAME TO idx_ts_arxiv_valid_abstracts_for_embedding_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_abstract_index_bm25
RENAME TO ts_arxiv_abstract_index_bm25_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_organizations_index
RENAME TO ts_arxiv_organizations_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_organizations_index_text
RENAME TO ts_arxiv_organizations_index_text_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_paper_id_index
RENAME TO ts_arxiv_paper_id_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_pkey
RENAME TO ts_arxiv_pkey_idx_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_pub_date_year_month
RENAME TO ts_arxiv_pub_date_year_month_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_pub_date_year_month_null_index
RENAME TO ts_arxiv_pub_date_year_month_null_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_summary_index
RENAME TO ts_arxiv_summary_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_title_index_bm25
RENAME TO ts_arxiv_title_index_bm25_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_url_index
RENAME TO ts_arxiv_url_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_validated_index
RENAME TO ts_arxiv_validated_index_old_split;
ALTER INDEX IF EXISTS public.ts_arxiv_vector_index
RENAME TO ts_arxiv_vector_index_old_split;

ALTER TABLE public.ts_arxiv
ADD CONSTRAINT ts_arxiv_pkey PRIMARY KEY (id);

ALTER TABLE public.ts_arxiv
ADD CONSTRAINT ts_arxiv_processing_node_id_fkey
FOREIGN KEY (processing_node_id) REFERENCES ts_processing_node(id);

CREATE UNIQUE INDEX ts_arxiv_paper_id_index
ON public.ts_arxiv USING btree (paper_id);

CREATE INDEX idx_categories_gin
ON public.ts_arxiv USING gin (categories);

CREATE INDEX idx_ts_arxiv_categories_flat_gin
ON public.ts_arxiv USING gin (categories_flat);

CREATE INDEX idx_ts_arxiv_citation_count_not_null
ON public.ts_arxiv USING btree (citation_count)
WHERE citation_count IS NOT NULL;

CREATE INDEX idx_ts_arxiv_created_at
ON public.ts_arxiv USING btree (created_at);

CREATE INDEX idx_ts_arxiv_hash
ON public.ts_arxiv USING btree (hash);

CREATE INDEX idx_ts_arxiv_orgs_nk_gin
ON public.ts_arxiv USING gin (orgs_nk jsonb_path_ops);

CREATE INDEX idx_ts_arxiv_orgs_ror_gin
ON public.ts_arxiv USING gin (orgs_ror jsonb_path_ops);

CREATE INDEX idx_ts_arxiv_priority
ON public.ts_arxiv USING btree (priority);

CREATE INDEX idx_ts_arxiv_processing_node_id
ON public.ts_arxiv USING btree (processing_node_id);

CREATE INDEX idx_ts_arxiv_ready
ON public.ts_arxiv USING btree (ready);

CREATE INDEX idx_ts_arxiv_stage
ON public.ts_arxiv USING btree (stage);

CREATE INDEX idx_ts_arxiv_stage_id_inc_updated_at
ON public.ts_arxiv USING btree (id) INCLUDE (updated_at)
WHERE stage > 0;

CREATE INDEX idx_ts_arxiv_status
ON public.ts_arxiv USING btree (processing_status);

CREATE INDEX idx_ts_arxiv_status_started
ON public.ts_arxiv USING btree (
    processing_status, processing_started_at
);

CREATE INDEX idx_ts_arxiv_valid_abstracts_for_embedding
ON public.ts_arxiv USING btree (id)
WHERE abstract IS NOT NULL AND abstract <> '';

CREATE INDEX ts_arxiv_abstract_index_bm25
ON public.ts_arxiv
USING psql_bm25s (
    psql_bm25s_tokenize_text(
        COALESCE(abstract, '')::text,
        true,
        NULL::text[],
        false,
        true
    )
)
WHERE btrim(COALESCE(abstract, '')::text) <> '';

CREATE INDEX ts_arxiv_organizations_index
ON public.ts_arxiv USING btree (organizations)
WHERE organizations IS NULL;

CREATE INDEX ts_arxiv_organizations_index_text
ON public.ts_arxiv USING btree (organizations);

CREATE INDEX ts_arxiv_pub_date_year_month
ON public.ts_arxiv USING btree (pub_date_year_month);

CREATE INDEX ts_arxiv_pub_date_year_month_null_index
ON public.ts_arxiv USING btree (pub_date_year_month)
WHERE pub_date_year_month IS NULL;

CREATE INDEX ts_arxiv_summary_index
ON public.ts_arxiv USING btree (summary)
WHERE summary IS NULL;

CREATE INDEX ts_arxiv_title_index_bm25
ON public.ts_arxiv
USING psql_bm25s (
    psql_bm25s_tokenize_text(
        COALESCE(title, '')::text,
        true,
        NULL::text[],
        false,
        true
    )
)
WHERE btrim(COALESCE(title, '')::text) <> '';

CREATE INDEX ts_arxiv_url_index
ON public.ts_arxiv USING btree (url);

CREATE INDEX ts_arxiv_validated_index
ON public.ts_arxiv USING btree (validated);

CREATE INDEX ts_arxiv_vector_index
ON public.ts_arxiv
USING vchordrq (vector halfvec_l2_ops)
WITH (options = $vchord$
    residual_quantization = true
    [build.internal]
    lists = [6500]
    build_threads = 4
    spherical_centroids = false
$vchord$);

ANALYZE public.ts_arxiv;
