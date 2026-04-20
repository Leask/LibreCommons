-- Add PubMed full-text availability marker derived from PMC OAI setSpec.
--
-- Usage:
--   psql "$DATABASE_URL" -f scripts/add_pubmed_open_access_column.sql

ALTER TABLE commons.data_pubmed
ADD COLUMN IF NOT EXISTS open_access boolean NOT NULL DEFAULT false;
