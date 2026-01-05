-- Refresh all materialized views in the pubmed schema
-- Usage: psql -d ii_dev -f refresh_pubmed_views.sql

BEGIN;

REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_abstracts;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_categories;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_introductions;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_pub_month;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_conclusion;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_pub_date;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_methods;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_results;
REFRESH MATERIALIZED VIEW pubmed.mv_pubmed_article_discussion;

COMMIT;
