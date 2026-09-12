\set ON_ERROR_STOP on

-- Prepare current Commons databases for exact II42 filtered top-k.
-- Frequently filtered metadata is included in the same II42 root so a
-- converged generation can resolve scope without a full heap-side predicate
-- scan. INCLUDE columns remain non-scoring metadata.
-- This file deliberately does not rename or drop production indexes.
-- Candidate names are not an application contract. Validate each candidate
-- with
-- ii42_index_status(), request-level correctness checks, and latency gates
-- before performing a short transactional name swap to the stable name.

\ir prepare_commons_ii42_filter_schema.sql

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_arxiv__title_abstract__ii42_candidate_idx
ON commons.data_arxiv USING ii42 (title, abstract)
INCLUDE (publish_date, categories, organizations)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    field_aware='true',
    auto_preload='90'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__title_abstract__ii42_candidate_idx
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
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    field_aware='true',
    auto_preload='100'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(abstract, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_ca__title_description__ii42_candidate_idx
ON commons.data_policy_ca USING ii42 (title, description)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    field_aware='true',
    auto_preload='50'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(description, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_tx__title_description__ii42_candidate_idx
ON commons.data_policy_tx USING ii42 (title, description)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    field_aware='true',
    auto_preload='30'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(description, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_wa__title_description__ii42_candidate_idx
ON commons.data_policy_wa USING ii42 (title, description)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    field_aware='true',
    auto_preload='40'
)
WHERE btrim(COALESCE(title, '')) <> ''
   OR btrim(COALESCE(description, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_ca_chunks__content__ii42_candidate_idx
ON commons.data_policy_ca_chunks USING ii42 (content)
INCLUDE (policy_ca_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_tx_chunks__content__ii42_candidate_idx
ON commons.data_policy_tx_chunks USING ii42 (content)
INCLUDE (policy_tx_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_policy_wa_chunks__content__ii42_candidate_idx
ON commons.data_policy_wa_chunks USING ii42 (content)
INCLUDE (policy_wa_doc_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    auto_preload='80'
)
WHERE btrim(COALESCE(content, '')) <> '';

CREATE INDEX CONCURRENTLY IF NOT EXISTS
    sys_chunks__content__ii42_candidate_idx
ON commons.sys_chunks USING ii42 (content)
INCLUDE (document_id)
WITH (
    sae='true',
    consistency=eventual,
    runtime_precision=fp16,
    semantic_impact_precision='u8',
    semantic_alpha_mass=0.50,
    auto_preload='20'
)
WHERE btrim(COALESCE(content, '')) <> '';
