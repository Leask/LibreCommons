-- Rebuild pubmed.ts_pubmed_articles so each article stores a single
-- paper-level vector directly on the main table.
--
-- Migration policy:
-- 1. Create a replacement table from the current ts_pubmed_articles payload.
-- 2. Fill the new vector column during INSERT by preferring the existing
--    abstract vector and falling back to the introduction vector.
-- 3. Prebuild the required indexes on the replacement table.
-- 4. Swap the rebuilt table into place.
-- 5. Rebind child foreign keys and recreate dependent materialized views.
--
-- Notes:
-- - This script intentionally avoids in-place UPDATE of
--   pubmed.ts_pubmed_articles.vector. Direct writes to the live table were
--   observed to fail with:
--   "cannot fetch toast data without an active snapshot".
-- - The old split vector tables are left in place for rollback and audit.
-- - The old main table is retained as
--   pubmed.ts_pubmed_articles_vector_split_old.

BEGIN;

DROP TABLE IF EXISTS pubmed.ts_pubmed_articles_unified_tmp;

CREATE TABLE pubmed.ts_pubmed_articles_unified_tmp (
    LIKE pubmed.ts_pubmed_articles
    INCLUDING DEFAULTS
    INCLUDING GENERATED
    INCLUDING IDENTITY
    INCLUDING STORAGE
    INCLUDING COMMENTS
);

INSERT INTO pubmed.ts_pubmed_articles_unified_tmp (
    article_id, article_uuid, pmid, pmcid, doi, publisher_id_raw,
    article_type_raw, title, nxml_chars, body_chars, word_count,
    ingest_ts, source_path, checksum_sha256, journal_id, dates_json,
    subjects_json, keywords, copyright_statement, copyright_year,
    license_text, license_href, license_type, holder,
    raw_permissions_xml, permissions_extras, stored_files_json,
    processing_status, trans_title, trans_title_lang, volume, issue,
    fpage, lpage, funding_statements, funders_json, self_uris_json,
    supplementary_json, oa_dir, ready, original_tar_storage_id, isbn,
    stage, vector
)
SELECT
    t.article_id,
    t.article_uuid,
    t.pmid,
    t.pmcid,
    t.doi,
    t.publisher_id_raw,
    t.article_type_raw,
    t.title,
    t.nxml_chars,
    t.body_chars,
    t.word_count,
    t.ingest_ts,
    t.source_path,
    t.checksum_sha256,
    t.journal_id,
    t.dates_json,
    t.subjects_json,
    t.keywords,
    t.copyright_statement,
    t.copyright_year,
    t.license_text,
    t.license_href,
    t.license_type,
    t.holder,
    t.raw_permissions_xml,
    t.permissions_extras,
    t.stored_files_json,
    t.processing_status,
    t.trans_title,
    t.trans_title_lang,
    t.volume,
    t.issue,
    t.fpage,
    t.lpage,
    t.funding_statements,
    t.funders_json,
    t.self_uris_json,
    t.supplementary_json,
    t.oa_dir,
    t.ready,
    t.original_tar_storage_id,
    t.isbn,
    t.stage,
    COALESCE(
        (abs.vector::text)::halfvec(256),
        (body.introduction_vector::text)::halfvec(256)
    ) AS vector
FROM pubmed.ts_pubmed_articles AS t
LEFT JOIN pubmed.ts_pubmed_embed_abstract_srv AS abs
    USING (article_id)
LEFT JOIN pubmed.ts_pubmed_embed_body_sections_srv AS body
    USING (article_id);

COMMIT;

CREATE UNIQUE INDEX ts_pubmed_articles_pkey_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (article_id);

CREATE UNIQUE INDEX ts_pubmed_articles_checksum_sha256_key_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (checksum_sha256);

CREATE UNIQUE INDEX ts_pubmed_articles_doi_key_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (doi);

CREATE UNIQUE INDEX ts_pubmed_articles_pmcid_key_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (pmcid);

CREATE UNIQUE INDEX ts_pubmed_articles_pmid_key_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (pmid);

CREATE INDEX idx_ts_pubmed_articles_journal_id_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (journal_id);

CREATE INDEX idx_ts_pubmed_articles_original_tar_storage_id_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (original_tar_storage_id);

CREATE INDEX idx_ts_pubmed_articles_original_tar_storage_id_null_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (original_tar_storage_id)
WHERE original_tar_storage_id IS NULL;

CREATE INDEX idx_ts_pubmed_articles_ready_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (ready);

CREATE INDEX idx_ts_pubmed_articles_stage_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (stage);

CREATE INDEX idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (article_id)
INCLUDE (ingest_ts)
WHERE stage > 0;

CREATE INDEX idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (
    SUBSTRING((article_id)::text FROM 1 FOR 1),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (
    SUBSTRING((article_id)::text FROM 1 FOR 2),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (
    SUBSTRING((article_id)::text FROM 1 FOR 3),
    ingest_ts DESC
)
WHERE stage > 0;

CREATE INDEX pubmed_ts_pubmed_articles_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp (article_uuid);

CREATE INDEX ts_pubmed_articles_title_bm25_idx_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp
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

CREATE INDEX ts_pubmed_articles_vector_index_tmp_unified
ON pubmed.ts_pubmed_articles_unified_tmp
USING vchordrq (vector halfvec_l2_ops)
WITH (options = $vchord$
    residual_quantization = true
    [build.internal]
    lists = [10000]
    build_threads = 4
    spherical_centroids = false
$vchord$);

ANALYZE pubmed.ts_pubmed_articles_unified_tmp;

BEGIN;

LOCK TABLE pubmed.ts_pubmed_articles IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_abstract_sections IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_acknowledgements IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_affiliations_raw IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_author_aff_keys IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_authors_raw IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_body_sections IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_counts IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_fs_map IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_article_references_raw IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_correspondence IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_figures IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_footnotes IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_processing_log IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_sections IN ACCESS EXCLUSIVE MODE;
LOCK TABLE pubmed.ts_pubmed_tables_meta IN ACCESS EXCLUSIVE MODE;

DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_categories;
DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_pub_date;
DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_pub_month;

ALTER TABLE pubmed.ts_pubmed_article_abstract_sections
DROP CONSTRAINT IF EXISTS ts_pubmed_article_abstract_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_acknowledgements
DROP CONSTRAINT IF EXISTS ts_pubmed_article_acknowledgements_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_affiliations_raw
DROP CONSTRAINT IF EXISTS ts_pubmed_article_affiliations_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_author_aff_keys
DROP CONSTRAINT IF EXISTS ts_pubmed_article_author_aff_keys_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_authors_raw
DROP CONSTRAINT IF EXISTS ts_pubmed_article_authors_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_body_sections
DROP CONSTRAINT IF EXISTS ts_pubmed_article_body_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_counts
DROP CONSTRAINT IF EXISTS ts_pubmed_article_counts_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_fs_map
DROP CONSTRAINT IF EXISTS ts_pubmed_article_fs_map_article_fk;
ALTER TABLE pubmed.ts_pubmed_article_fs_map
DROP CONSTRAINT IF EXISTS ts_pubmed_article_fs_map_pmcid_fk;
ALTER TABLE pubmed.ts_pubmed_article_references_raw
DROP CONSTRAINT IF EXISTS ts_pubmed_article_references_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_correspondence
DROP CONSTRAINT IF EXISTS ts_pubmed_correspondence_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_figures
DROP CONSTRAINT IF EXISTS ts_pubmed_figures_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_footnotes
DROP CONSTRAINT IF EXISTS ts_pubmed_footnotes_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_processing_log
DROP CONSTRAINT IF EXISTS ts_pubmed_processing_log_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_sections
DROP CONSTRAINT IF EXISTS ts_pubmed_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_tables_meta
DROP CONSTRAINT IF EXISTS ts_pubmed_tables_meta_article_id_fkey;

ALTER TABLE pubmed.ts_pubmed_articles
RENAME TO ts_pubmed_articles_vector_split_old;

ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_journal_id
RENAME TO idx_ts_pubmed_articles_journal_id_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_original_tar_storage_id
RENAME TO idx_ts_pubmed_articles_original_tar_storage_id_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_original_tar_storage_id_null
RENAME TO idx_ts_pubmed_articles_original_tar_storage_id_null_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_ready
RENAME TO idx_ts_pubmed_articles_ready_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_stage
RENAME TO idx_ts_pubmed_articles_stage_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts
RENAME TO idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc
RENAME TO idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc
RENAME TO idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc_old_split;
ALTER INDEX IF EXISTS pubmed.idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc
RENAME TO idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc_old_split;
ALTER INDEX IF EXISTS pubmed.pubmed_ts_pubmed_articles
RENAME TO pubmed_ts_pubmed_articles_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_checksum_sha256_key
RENAME TO ts_pubmed_articles_checksum_sha256_key_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_doi_key
RENAME TO ts_pubmed_articles_doi_key_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_pkey
RENAME TO ts_pubmed_articles_pkey_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_pmcid_key
RENAME TO ts_pubmed_articles_pmcid_key_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_pmid_key
RENAME TO ts_pubmed_articles_pmid_key_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_title_bm25_idx
RENAME TO ts_pubmed_articles_title_bm25_idx_old_split;
ALTER INDEX IF EXISTS pubmed.ts_pubmed_articles_vector_index
RENAME TO ts_pubmed_articles_vector_index_old_split;

ALTER TABLE pubmed.ts_pubmed_articles_unified_tmp
RENAME TO ts_pubmed_articles;

ALTER INDEX pubmed.ts_pubmed_articles_pkey_tmp_unified
RENAME TO ts_pubmed_articles_pkey;
ALTER INDEX pubmed.ts_pubmed_articles_checksum_sha256_key_tmp_unified
RENAME TO ts_pubmed_articles_checksum_sha256_key;
ALTER INDEX pubmed.ts_pubmed_articles_doi_key_tmp_unified
RENAME TO ts_pubmed_articles_doi_key;
ALTER INDEX pubmed.ts_pubmed_articles_pmcid_key_tmp_unified
RENAME TO ts_pubmed_articles_pmcid_key;
ALTER INDEX pubmed.ts_pubmed_articles_pmid_key_tmp_unified
RENAME TO ts_pubmed_articles_pmid_key;
ALTER INDEX pubmed.idx_ts_pubmed_articles_journal_id_tmp_unified
RENAME TO idx_ts_pubmed_articles_journal_id;
ALTER INDEX pubmed.idx_ts_pubmed_articles_original_tar_storage_id_tmp_unified
RENAME TO idx_ts_pubmed_articles_original_tar_storage_id;
ALTER INDEX pubmed.idx_ts_pubmed_articles_original_tar_storage_id_null_tmp_unified
RENAME TO idx_ts_pubmed_articles_original_tar_storage_id_null;
ALTER INDEX pubmed.idx_ts_pubmed_articles_ready_tmp_unified
RENAME TO idx_ts_pubmed_articles_ready;
ALTER INDEX pubmed.idx_ts_pubmed_articles_stage_tmp_unified
RENAME TO idx_ts_pubmed_articles_stage;
ALTER INDEX pubmed.idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts_tmp_unified
RENAME TO idx_ts_pubmed_articles_stage_article_id_inc_ingest_ts;
ALTER INDEX pubmed.idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc_tmp_unified
RENAME TO idx_ts_pubmed_articles_stage_prefix1_ingest_ts_desc;
ALTER INDEX pubmed.idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc_tmp_unified
RENAME TO idx_ts_pubmed_articles_stage_prefix2_ingest_ts_desc;
ALTER INDEX pubmed.idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc_tmp_unified
RENAME TO idx_ts_pubmed_articles_stage_prefix3_ingest_ts_desc;
ALTER INDEX pubmed.pubmed_ts_pubmed_articles_tmp_unified
RENAME TO pubmed_ts_pubmed_articles;
ALTER INDEX pubmed.ts_pubmed_articles_title_bm25_idx_tmp_unified
RENAME TO ts_pubmed_articles_title_bm25_idx;
ALTER INDEX pubmed.ts_pubmed_articles_vector_index_tmp_unified
RENAME TO ts_pubmed_articles_vector_index;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_pkey
PRIMARY KEY USING INDEX ts_pubmed_articles_pkey;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_checksum_sha256_key
UNIQUE USING INDEX ts_pubmed_articles_checksum_sha256_key;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_doi_key
UNIQUE USING INDEX ts_pubmed_articles_doi_key;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_pmcid_key
UNIQUE USING INDEX ts_pubmed_articles_pmcid_key;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_pmid_key
UNIQUE USING INDEX ts_pubmed_articles_pmid_key;

ALTER TABLE pubmed.ts_pubmed_articles
ADD CONSTRAINT ts_pubmed_articles_journal_id_fkey
FOREIGN KEY (journal_id)
REFERENCES pubmed.ts_pubmed_journals (journal_id)
NOT VALID;

ALTER SEQUENCE pubmed.ts_pubmed_articles_article_id_seq
OWNED BY pubmed.ts_pubmed_articles.article_id;

ALTER TABLE pubmed.ts_pubmed_article_abstract_sections
ADD CONSTRAINT ts_pubmed_article_abstract_sections_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_acknowledgements
ADD CONSTRAINT ts_pubmed_article_acknowledgements_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_affiliations_raw
ADD CONSTRAINT ts_pubmed_article_affiliations_raw_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_author_aff_keys
ADD CONSTRAINT ts_pubmed_article_author_aff_keys_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_authors_raw
ADD CONSTRAINT ts_pubmed_article_authors_raw_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_body_sections
ADD CONSTRAINT ts_pubmed_article_body_sections_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_counts
ADD CONSTRAINT ts_pubmed_article_counts_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_fs_map
ADD CONSTRAINT ts_pubmed_article_fs_map_article_fk
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_fs_map
ADD CONSTRAINT ts_pubmed_article_fs_map_pmcid_fk
FOREIGN KEY (pmcid)
REFERENCES pubmed.ts_pubmed_articles (pmcid)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_article_references_raw
ADD CONSTRAINT ts_pubmed_article_references_raw_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_correspondence
ADD CONSTRAINT ts_pubmed_correspondence_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_figures
ADD CONSTRAINT ts_pubmed_figures_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_footnotes
ADD CONSTRAINT ts_pubmed_footnotes_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_processing_log
ADD CONSTRAINT ts_pubmed_processing_log_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_sections
ADD CONSTRAINT ts_pubmed_sections_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

ALTER TABLE pubmed.ts_pubmed_tables_meta
ADD CONSTRAINT ts_pubmed_tables_meta_article_id_fkey
FOREIGN KEY (article_id)
REFERENCES pubmed.ts_pubmed_articles (article_id)
ON DELETE CASCADE NOT VALID;

COMMIT;

ALTER TABLE pubmed.ts_pubmed_articles
VALIDATE CONSTRAINT ts_pubmed_articles_journal_id_fkey;

ALTER TABLE pubmed.ts_pubmed_article_abstract_sections
VALIDATE CONSTRAINT ts_pubmed_article_abstract_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_acknowledgements
VALIDATE CONSTRAINT ts_pubmed_article_acknowledgements_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_affiliations_raw
VALIDATE CONSTRAINT ts_pubmed_article_affiliations_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_author_aff_keys
VALIDATE CONSTRAINT ts_pubmed_article_author_aff_keys_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_authors_raw
VALIDATE CONSTRAINT ts_pubmed_article_authors_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_body_sections
VALIDATE CONSTRAINT ts_pubmed_article_body_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_counts
VALIDATE CONSTRAINT ts_pubmed_article_counts_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_article_fs_map
VALIDATE CONSTRAINT ts_pubmed_article_fs_map_article_fk;
ALTER TABLE pubmed.ts_pubmed_article_fs_map
VALIDATE CONSTRAINT ts_pubmed_article_fs_map_pmcid_fk;
ALTER TABLE pubmed.ts_pubmed_article_references_raw
VALIDATE CONSTRAINT ts_pubmed_article_references_raw_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_correspondence
VALIDATE CONSTRAINT ts_pubmed_correspondence_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_figures
VALIDATE CONSTRAINT ts_pubmed_figures_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_footnotes
VALIDATE CONSTRAINT ts_pubmed_footnotes_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_processing_log
VALIDATE CONSTRAINT ts_pubmed_processing_log_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_sections
VALIDATE CONSTRAINT ts_pubmed_sections_article_id_fkey;
ALTER TABLE pubmed.ts_pubmed_tables_meta
VALIDATE CONSTRAINT ts_pubmed_tables_meta_article_id_fkey;

CREATE MATERIALIZED VIEW pubmed.mv_pubmed_article_categories AS
WITH subjects AS (
    SELECT
        ts_pubmed_articles.article_id,
        ARRAY(
            SELECT DISTINCT
                TRIM(BOTH '"' FROM jsonb_array_elements_text.value) AS btrim
            FROM jsonb_array_elements_text(
                CASE
                    WHEN jsonb_typeof(ts_pubmed_articles.subjects_json)
                         = 'object'
                     AND jsonb_typeof(
                        ts_pubmed_articles.subjects_json -> 'heading'
                     ) = 'array'
                    THEN ts_pubmed_articles.subjects_json -> 'heading'
                    ELSE '[]'::jsonb
                END
            ) AS jsonb_array_elements_text(value)
        ) AS subject_labels
    FROM pubmed.ts_pubmed_articles
),
keywords AS (
    SELECT
        ts_pubmed_articles.article_id,
        COALESCE(ts_pubmed_articles.keywords, '{}'::text[]) AS keyword_labels
    FROM pubmed.ts_pubmed_articles
)
SELECT
    a.article_id,
    array_remove(array_cat(a.subject_labels, k.keyword_labels), '') AS categories_flat
FROM subjects AS a
JOIN keywords AS k USING (article_id);

CREATE UNIQUE INDEX mv_pubmed_article_categories_uidx
ON pubmed.mv_pubmed_article_categories (article_id);

CREATE INDEX idx_mv_pubmed_article_categories_id
ON pubmed.mv_pubmed_article_categories (article_id);

CREATE MATERIALIZED VIEW pubmed.mv_pubmed_article_pub_date AS
WITH date_entries AS (
    SELECT
        a.article_id,
        e.key AS date_key,
        e.value AS date_value,
        row_number() OVER (
            PARTITION BY a.article_id
            ORDER BY CASE e.key
                WHEN 'epub' THEN 1
                WHEN 'ppub' THEN 2
                WHEN 'collection' THEN 3
                WHEN 'accepted' THEN 4
                WHEN 'received' THEN 5
                ELSE 6
            END,
            e.key
        ) AS source_priority
    FROM pubmed.ts_pubmed_articles AS a
    CROSS JOIN LATERAL jsonb_each_text(
        CASE
            WHEN jsonb_typeof(a.dates_json) = 'object'
            THEN a.dates_json
            ELSE '{}'::jsonb
        END
    ) AS e(key, value)
    WHERE e.value IS NOT NULL
      AND btrim(e.value) <> ''
),
normalized AS (
    SELECT
        d.article_id,
        d.date_key,
        d.source_priority,
        p.date_year,
        p.date_month,
        p.date_day,
        p.date_yyyymmdd,
        p.date_start,
        p.date_end
    FROM date_entries AS d
    CROSS JOIN LATERAL pubmed.parse_pubmed_date(d.date_value) AS p(
        date_year,
        date_month,
        date_day,
        date_yyyymmdd,
        date_start,
        date_end
    )
),
ranked AS (
    SELECT
        n.article_id,
        n.date_key,
        n.source_priority,
        n.date_year,
        n.date_month,
        n.date_day,
        n.date_yyyymmdd,
        n.date_start,
        n.date_end,
        row_number() OVER (
            PARTITION BY n.article_id
            ORDER BY n.source_priority,
            CASE
                WHEN n.date_day IS NOT NULL THEN 1
                WHEN n.date_month IS NOT NULL THEN 2
                ELSE 3
            END,
            n.date_start,
            n.date_end
        ) AS rn
    FROM normalized AS n
)
SELECT
    a.article_id,
    r.date_key AS pub_date_source,
    r.date_year AS pub_date_year,
    CASE
        WHEN r.date_year IS NULL THEN NULL::integer
        WHEN r.date_month IS NULL THEN r.date_year * 100
        ELSE r.date_year * 100 + r.date_month
    END AS pub_date_year_month,
    r.date_yyyymmdd AS pub_date_yyyymmdd,
    r.date_start AS pub_date_first_day,
    r.date_end AS pub_date_last_day,
    r.date_month,
    r.date_day
FROM pubmed.ts_pubmed_articles AS a
LEFT JOIN ranked AS r
    ON a.article_id = r.article_id
   AND r.rn = 1;

CREATE UNIQUE INDEX mv_pubmed_article_pub_date_uidx
ON pubmed.mv_pubmed_article_pub_date (article_id);

CREATE UNIQUE INDEX idx_mv_pubmed_article_pub_date_id
ON pubmed.mv_pubmed_article_pub_date (article_id);

CREATE INDEX idx_mv_pubmed_article_pub_date_first_last
ON pubmed.mv_pubmed_article_pub_date (
    pub_date_first_day,
    pub_date_last_day
);

CREATE INDEX idx_mv_pubmed_article_pub_date_yyyymmdd
ON pubmed.mv_pubmed_article_pub_date (pub_date_yyyymmdd);

CREATE MATERIALIZED VIEW pubmed.mv_pubmed_article_pub_month AS
SELECT
    article_id,
    COALESCE(
        to_char(
            to_date(
                NULLIF(
                    (
                        CASE
                            WHEN jsonb_typeof(dates_json) = 'object'
                            THEN dates_json
                            ELSE '{}'::jsonb
                        END
                    ) ->> 'ppub',
                    ''
                ),
                'YYYY-MM-DD'
            ),
            'YYYYMM'
        ),
        to_char(
            to_date(
                NULLIF(
                    (
                        CASE
                            WHEN jsonb_typeof(dates_json) = 'object'
                            THEN dates_json
                            ELSE '{}'::jsonb
                        END
                    ) ->> 'epub',
                    ''
                ),
                'YYYY-MM-DD'
            ),
            'YYYYMM'
        ),
        to_char(
            to_date(
                NULLIF(
                    (
                        CASE
                            WHEN jsonb_typeof(dates_json) = 'object'
                            THEN dates_json
                            ELSE '{}'::jsonb
                        END
                    ) ->> 'collection',
                    ''
                ),
                'YYYY-MM-DD'
            ),
            'YYYYMM'
        ),
        to_char(
            to_date(
                NULLIF(
                    (
                        CASE
                            WHEN jsonb_typeof(dates_json) = 'object'
                            THEN dates_json
                            ELSE '{}'::jsonb
                        END
                    ) ->> 'pmc-release',
                    ''
                ),
                'YYYY-MM-DD'
            ),
            'YYYYMM'
        ),
        '000000'
    )::integer AS pub_date_year_month
FROM pubmed.ts_pubmed_articles;

CREATE UNIQUE INDEX mv_pubmed_article_pub_month_uidx
ON pubmed.mv_pubmed_article_pub_month (article_id);

CREATE INDEX idx_mv_pubmed_article_pub_month_id
ON pubmed.mv_pubmed_article_pub_month (article_id);

ANALYZE pubmed.ts_pubmed_articles;
