-- Normalize commons.data_arxiv.publish_date to YYYYMMDD semantics.
--
-- Existing rows currently use YYYYMM. This migration rewrites them to
-- YYYYMM00 so arXiv can share the same integer date layout as the other
-- datasets. New OAI ingests should write full YYYYMMDD based on the arXiv
-- `created` field.

ALTER TABLE commons.data_arxiv
    DROP CONSTRAINT IF EXISTS data_arxiv_publish_date_valid;

ALTER TABLE commons.data_arxiv
    ADD CONSTRAINT data_arxiv_publish_date_valid CHECK (
        publish_date IS NOT NULL
        AND publish_date BETWEEN 19000000 AND 21001231
        AND ((publish_date / 100) % 100) BETWEEN 0 AND 12
        AND (publish_date % 100) BETWEEN 0 AND 31
    ) NOT VALID;

UPDATE commons.data_arxiv
SET publish_date = publish_date * 100
WHERE publish_date BETWEEN 190001 AND 210012;

ALTER TABLE commons.data_arxiv
    VALIDATE CONSTRAINT data_arxiv_publish_date_valid;

ANALYZE commons.data_arxiv;

SELECT MIN(publish_date) AS min_publish_date,
       MAX(publish_date) AS max_publish_date,
       COUNT(*) FILTER (
           WHERE publish_date BETWEEN 190001 AND 210012
       ) AS legacy_yyyymm_rows,
       COUNT(*) FILTER (
           WHERE publish_date % 100 = 0
       ) AS zero_day_rows
FROM commons.data_arxiv;
