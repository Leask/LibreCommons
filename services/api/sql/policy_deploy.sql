  CREATE INDEX CONCURRENTLY idx_doc_version_cutoff_desc
  ON sage_us_ca.doc_version
  ((COALESCE(as_of_date, effective_from, published_at, authored_at)) DESC);
