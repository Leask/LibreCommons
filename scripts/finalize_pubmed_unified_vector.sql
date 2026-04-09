-- Finish post-cutover cleanup for PubMed unified-vector migration.
--
-- Expected precondition:
-- - pubmed.ts_pubmed_articles already points at the rebuilt unified-vector
--   table.
-- - pubmed.ts_pubmed_articles_vector_split_old exists as the preserved
--   pre-swap table.
--
-- This script is safe to rerun. It validates the replacement table's foreign
-- keys and recreates the dependent materialized views/indexes that may have
-- been dropped during cutover.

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

DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_categories;
DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_pub_date;
DROP MATERIALIZED VIEW IF EXISTS pubmed.mv_pubmed_article_pub_month;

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
    array_remove(array_cat(a.subject_labels, k.keyword_labels), '') AS
        categories_flat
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
