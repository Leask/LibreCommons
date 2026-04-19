-- Legacy PubMed unified-vector migration placeholder.
--
-- PubMed now lives in commons.data_pubmed with PMCID as the primary key, and
-- paper-level vector data is stored directly on the main table.
--
-- Keep this file as a safe maintenance entrypoint for operators that still
-- reference the historical script name.

ALTER TABLE commons.data_pubmed
VALIDATE CONSTRAINT data_pubmed_nlm_ta_fkey;

ANALYZE commons.data_pubmed;
