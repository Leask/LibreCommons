BEGIN;

-- 1. Migrate mv_pubmed_article_abstracts -> ts_pubmed_article_abstracts
CREATE TABLE pubmed.ts_pubmed_article_abstracts AS SELECT * FROM pubmed.mv_pubmed_article_abstracts;
-- Recreate indexes (renaming mv_ to ts_)
CREATE UNIQUE INDEX ts_pubmed_article_abstracts_uidx ON pubmed.ts_pubmed_article_abstracts (article_id);


-- 2. Migrate mv_pubmed_article_categories -> ts_pubmed_article_categories
CREATE TABLE pubmed.ts_pubmed_article_categories AS SELECT * FROM pubmed.mv_pubmed_article_categories;
-- Recreate indexes
CREATE UNIQUE INDEX ts_pubmed_article_categories_uidx ON pubmed.ts_pubmed_article_categories (article_id);


-- 3. Migrate mv_pubmed_article_introductions -> ts_pubmed_article_introductions
CREATE TABLE pubmed.ts_pubmed_article_introductions AS SELECT * FROM pubmed.mv_pubmed_article_introductions;
-- Recreate indexes
CREATE UNIQUE INDEX ts_pubmed_article_introductions_uidx ON pubmed.ts_pubmed_article_introductions (article_id);


-- 4. Migrate mv_pubmed_article_pub_date -> ts_pubmed_article_pub_date
CREATE TABLE pubmed.ts_pubmed_article_pub_date AS SELECT * FROM pubmed.mv_pubmed_article_pub_date;
-- Recreate indexes
CREATE UNIQUE INDEX ts_pubmed_article_pub_date_uidx ON pubmed.ts_pubmed_article_pub_date (article_id);
CREATE INDEX idx_ts_pubmed_article_pub_date_id ON pubmed.ts_pubmed_article_pub_date (article_id);
CREATE INDEX idx_ts_pubmed_article_pub_date_first_last ON pubmed.ts_pubmed_article_pub_date (pub_date_first_day, pub_date_last_day);
CREATE INDEX idx_ts_pubmed_article_pub_date_yyyymmdd ON pubmed.ts_pubmed_article_pub_date (pub_date_yyyymmdd);

COMMIT;
