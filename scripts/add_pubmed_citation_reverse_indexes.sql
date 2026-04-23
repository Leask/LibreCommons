CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed_citation__pmcid__by_pmcid__idx
ON commons.data_pubmed_citation USING btree (pmcid, by_pmcid)
WHERE pmcid IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed_citation__pmid__by_pmcid__idx
ON commons.data_pubmed_citation USING btree (pmid, by_pmcid)
WHERE pmid IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed_citation__doi__by_pmcid__idx
ON commons.data_pubmed_citation USING btree (doi, by_pmcid)
WHERE doi IS NOT NULL;

ANALYZE commons.data_pubmed_citation (
    by_pmcid,
    pmcid,
    pmid,
    doi
);
