
-- Drop 'ready' column from commons.data_pubmed
ALTER TABLE commons.data_pubmed DROP COLUMN IF EXISTS ready;
