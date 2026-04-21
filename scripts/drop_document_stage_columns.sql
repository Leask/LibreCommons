ALTER TABLE commons.data_arxiv
DROP COLUMN IF EXISTS stage;

ALTER TABLE commons.data_pubmed
DROP COLUMN IF EXISTS stage;
