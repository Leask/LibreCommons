-- Add exact-match index for PubMed journal title lookups.
--
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_pubmed_journal_title_index.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed_journals__title__idx
ON commons.data_pubmed_journals (title);

-- Verification
SELECT schemaname, tablename, indexname
FROM pg_indexes
WHERE schemaname = 'commons'
  AND tablename = 'data_pubmed_journals'
  AND indexname = 'data_pubmed_journals__title__idx';
