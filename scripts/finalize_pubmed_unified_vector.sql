-- Finish PubMed main-table maintenance after schema cleanup.
--
-- PubMed now lives in commons.data_pubmed with PMCID as the primary key. Historical
-- materialized-view rebuilds are obsolete.

ALTER TABLE commons.data_pubmed
VALIDATE CONSTRAINT data_pubmed_nlm_ta_fkey;

ANALYZE commons.data_pubmed;
