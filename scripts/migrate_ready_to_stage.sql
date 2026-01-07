
-- Migrate ts_arxiv: Set stage=1 where ready=TRUE
UPDATE ts_arxiv
SET stage = 1
WHERE ready = TRUE;

-- Migrate pubmed.ts_pubmed_articles: Set stage=1 where ready=TRUE
UPDATE pubmed.ts_pubmed_articles
SET stage = 1
WHERE ready = TRUE;
