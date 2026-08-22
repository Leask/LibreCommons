\set ON_ERROR_STOP on

-- Prepare current Commons databases for exact II42 filtered top-k. This file
-- deliberately does not rename or drop production indexes. Validate each
-- candidate with ii42_index_status(), request-level correctness checks, and
-- latency gates before performing a short transactional name swap.

\ir prepare_commons_ii42_filter_schema.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_arxiv__title_abstract__ii42_scope_v2_next_idx
ON commons.data_arxiv USING ii42 (title, abstract)
INCLUDE (publish_date, categories, organizations)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    field_aware='true',
    auto_preload='100'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__title_abstract__ii42_scope_v2_next_idx
ON commons.data_pubmed USING ii42 (title, abstract)
INCLUDE (
    publish_date,
    publish_date_start_bound,
    publish_date_end_bound,
    publish_date_has_day,
    categories,
    journal_title,
    nlm_ta
)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    field_aware='true',
    auto_preload='100'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_ca_chunks__content__ii42_scope_v2_next_idx
ON commons.data_policy_ca_chunks USING ii42 (content)
INCLUDE (policy_ca_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_tx_chunks__content__ii42_scope_v2_next_idx
ON commons.data_policy_tx_chunks USING ii42 (content)
INCLUDE (policy_tx_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_wa_chunks__content__ii42_scope_v2_next_idx
ON commons.data_policy_wa_chunks USING ii42 (content)
INCLUDE (policy_wa_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    sys_chunks__content__ii42_scope_v2_next_idx
ON commons.sys_chunks USING ii42 (content)
INCLUDE (document_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    auto_preload='20'
)
WHERE btrim(COALESCE(content, '')) <> '';
