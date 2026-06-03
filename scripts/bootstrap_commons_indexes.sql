-- Build constraints, foreign keys, and indexes for the current
-- II-Commons PostgreSQL schema.
-- Generated from AWS production ii_dev on 2026-04-24.
-- Run scripts/bootstrap_commons_schema.sql first, load data, then run this
-- file. The psql_bm25s indexes require loaded corpus rows and should not be
-- built on a completely empty bootstrap database.
-- These statements intentionally use regular CREATE INDEX output from
-- pg_dump, not CONCURRENTLY, because this file is for initialization.

--
-- PostgreSQL database dump
--

\restrict ITKxu6BfgXSZYvGIFvodKJrhROYOSCGYbxmfuNILf4Bb7VP7A0pPatGGWPsrc3C

-- Dumped from database version 18.3 (Debian 18.3-1.pgdg13+1)
-- Dumped by pg_dump version 18.3 (Debian 18.3-1.pgdg13+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

--
-- Name: agent_history agent_history_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_history
    ADD CONSTRAINT agent_history_pkey PRIMARY KEY (id);


--
-- Name: agent_sessions agent_sessions_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_sessions
    ADD CONSTRAINT agent_sessions_pkey PRIMARY KEY (id);


--
-- Name: agent_sessions agent_sessions_session_id_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_sessions
    ADD CONSTRAINT agent_sessions_session_id_key UNIQUE (session_id);


--
-- Name: data_arxiv_organizations data_arxiv_organizations_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_arxiv_organizations
    ADD CONSTRAINT data_arxiv_organizations_pkey PRIMARY KEY (id);


--
-- Name: data_arxiv data_arxiv_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_arxiv
    ADD CONSTRAINT data_arxiv_pkey PRIMARY KEY (id);


--
-- Name: data_policy_ca_chunks data_policy_ca_chunks_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca_chunks
    ADD CONSTRAINT data_policy_ca_chunks_pkey PRIMARY KEY (id);


--
-- Name: data_policy_ca_chunks data_policy_ca_chunks_policy_ca_doc_id_ordinal_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca_chunks
    ADD CONSTRAINT data_policy_ca_chunks_policy_ca_doc_id_ordinal_key UNIQUE (policy_ca_doc_id, ordinal);


--
-- Name: data_policy_ca_chunks_reordered_exp data_policy_ca_chunks_reordered_exp_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca_chunks_reordered_exp
    ADD CONSTRAINT data_policy_ca_chunks_reordered_exp_pkey PRIMARY KEY (id);


--
-- Name: data_policy_ca data_policy_ca_jurisdiction_id_canonical_key_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca
    ADD CONSTRAINT data_policy_ca_jurisdiction_id_canonical_key_key UNIQUE (jurisdiction_id, canonical_key);


--
-- Name: data_policy_ca data_policy_ca_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca
    ADD CONSTRAINT data_policy_ca_pkey PRIMARY KEY (id);


--
-- Name: data_policy_issuing_body data_policy_issuing_body_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_issuing_body
    ADD CONSTRAINT data_policy_issuing_body_pkey PRIMARY KEY (id);


--
-- Name: data_policy_jurisdiction data_policy_jurisdiction_code_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_jurisdiction
    ADD CONSTRAINT data_policy_jurisdiction_code_key UNIQUE (code);


--
-- Name: data_policy_jurisdiction data_policy_jurisdiction_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_jurisdiction
    ADD CONSTRAINT data_policy_jurisdiction_pkey PRIMARY KEY (id);


--
-- Name: data_policy_source data_policy_source_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_source
    ADD CONSTRAINT data_policy_source_pkey PRIMARY KEY (id);


--
-- Name: data_policy_source data_policy_source_slug_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_source
    ADD CONSTRAINT data_policy_source_slug_key UNIQUE (slug);


--
-- Name: data_github_doc data_github_doc_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_github_doc
    ADD CONSTRAINT data_github_doc_pkey PRIMARY KEY (id);


--
-- Name: data_github_doc data_github_doc_repo_id_path_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_github_doc
    ADD CONSTRAINT data_github_doc_repo_id_path_key UNIQUE (repo_id, path);


--
-- Name: sys_hamster_runs sys_hamster_runs_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_hamster_runs
    ADD CONSTRAINT sys_hamster_runs_pkey PRIMARY KEY (id);


--
-- Name: data_github_repo data_github_repo_owner_repo_branch_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_github_repo
    ADD CONSTRAINT data_github_repo_owner_repo_branch_key UNIQUE (owner, repo, branch);


--
-- Name: data_github_repo data_github_repo_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_github_repo
    ADD CONSTRAINT data_github_repo_pkey PRIMARY KEY (id);


--
-- Name: data_pubmed data_pubmed_checksum_sha256_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed
    ADD CONSTRAINT data_pubmed_checksum_sha256_key UNIQUE (checksum_sha256);


--
-- Name: data_pubmed data_pubmed_doi_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed
    ADD CONSTRAINT data_pubmed_doi_key UNIQUE (doi);


--
-- Name: data_pubmed_journals data_pubmed_journals_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed_journals
    ADD CONSTRAINT data_pubmed_journals_pkey PRIMARY KEY (nlm_ta);


--
-- Name: data_pubmed data_pubmed_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed
    ADD CONSTRAINT data_pubmed_pkey PRIMARY KEY (pmcid);


--
-- Name: data_pubmed data_pubmed_pmid_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed
    ADD CONSTRAINT data_pubmed_pmid_key UNIQUE (pmid);


--
-- Name: sys_cache sys_cache_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_cache
    ADD CONSTRAINT sys_cache_pkey PRIMARY KEY (id);


--
-- Name: sys_chunks sys_chunks_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_chunks
    ADD CONSTRAINT sys_chunks_pkey PRIMARY KEY (id);


--
-- Name: sys_locks sys_locks_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_locks
    ADD CONSTRAINT sys_locks_pkey PRIMARY KEY (lock_key);


--
-- Name: sys_md_queue sys_md_queue_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_md_queue
    ADD CONSTRAINT sys_md_queue_pkey PRIMARY KEY (unified_id);


--
-- Name: sys_oai sys_oai_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_oai
    ADD CONSTRAINT sys_oai_pkey PRIMARY KEY (worker);


--
-- Name: user_keys user_keys_key_prefix_key; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.user_keys
    ADD CONSTRAINT user_keys_key_prefix_key UNIQUE (key_prefix);


--
-- Name: user_keys user_keys_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.user_keys
    ADD CONSTRAINT user_keys_pkey PRIMARY KEY (id);


--
-- Name: user_usage_limits user_usage_limits_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.user_usage_limits
    ADD CONSTRAINT user_usage_limits_pkey PRIMARY KEY (user_sub);


--
-- Name: user_usage user_usage_pkey; Type: CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.user_usage
    ADD CONSTRAINT user_usage_pkey PRIMARY KEY (user_sub, period_start);


--
-- Name: agent_history__created_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_history__created_at__idx ON commons.agent_history USING btree (created_at);


--
-- Name: agent_history__session_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_history__session_id__idx ON commons.agent_history USING btree (session_id);


--
-- Name: agent_history__token__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_history__token__idx ON commons.agent_history USING btree (token);


--
-- Name: agent_sessions__created_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_sessions__created_at__idx ON commons.agent_sessions USING btree (created_at);


--
-- Name: agent_sessions__session_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_sessions__session_id__idx ON commons.agent_sessions USING btree (session_id);


--
-- Name: agent_sessions__topic__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_sessions__topic__idx ON commons.agent_sessions USING btree (topic);


--
-- Name: agent_sessions__updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX agent_sessions__updated_at__idx ON commons.agent_sessions USING btree (updated_at);


--
-- Name: data_arxiv__categories__gin_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__categories__gin_idx ON commons.data_arxiv USING gin (categories) WHERE (cardinality(categories) > 0);


--
-- Name: data_arxiv__categories_text__trgm_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__categories_text__trgm_idx ON commons.data_arxiv USING gin ((commons.text_array_to_search_text(categories)) public.gin_trgm_ops) WHERE (cardinality(categories) > 0);


--
-- Name: data_arxiv__citation_count_not_null__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__citation_count_not_null__idx ON commons.data_arxiv USING btree (citation_count) WHERE (citation_count IS NOT NULL);


--
-- Name: data_arxiv__id_text_pattern__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__id_text_pattern__idx ON commons.data_arxiv USING btree (((id)::text) text_pattern_ops);


--
-- Name: data_arxiv__organizations__trgm_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__organizations__trgm_idx ON commons.data_arxiv USING gin (organizations public.gin_trgm_ops);


--
-- Name: data_arxiv__publish_date__id_text__include_updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__publish_date__id_text__include_updated_at__idx ON commons.data_arxiv USING btree (publish_date, ((id)::text)) INCLUDE (updated_at) WHERE (publish_date > 0);


--
-- Name: data_arxiv__publish_date__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__publish_date__idx ON commons.data_arxiv USING btree (publish_date);


--
-- Name: data_arxiv__title_abstract__field_aware_bm25_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__title_abstract__field_aware_bm25_idx ON commons.data_arxiv USING psql_bm25s (title, abstract) WITH (field_aware='true', consistency=eventual) WHERE ((btrim(COALESCE(title, ''::text)) <> ''::text) OR (btrim(COALESCE(abstract, ''::text)) <> ''::text));


--
-- Name: data_arxiv__updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__updated_at__idx ON commons.data_arxiv USING btree (updated_at);


--
-- Name: data_arxiv__vector__vchord_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv__vector__vchord_idx ON commons.data_arxiv USING vchordrq (vector public.rabitq8_l2_ops) WITH (options='
    [build.internal]
    lists = [8000]
    build_threads = 4
    spherical_centroids = false
', probes='256') WHERE (vector IS NOT NULL);


--
-- Name: data_arxiv_organizations__name__trgm_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_arxiv_organizations__name__trgm_idx ON commons.data_arxiv_organizations USING gin (name public.gin_trgm_ops);


--
-- Name: data_arxiv_organizations__nk_id__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_arxiv_organizations__nk_id__uidx ON commons.data_arxiv_organizations USING btree (nk_id) WHERE (nk_id IS NOT NULL);


--
-- Name: data_arxiv_organizations__ror_id__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_arxiv_organizations__ror_id__uidx ON commons.data_arxiv_organizations USING btree (ror_id) WHERE (ror_id IS NOT NULL);


--
-- Name: data_github_doc__active_updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_github_doc__active_updated_at__idx ON commons.data_github_doc USING btree (active, updated_at);


--
-- Name: data_github_doc__repo_id_active_path__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_github_doc__repo_id_active_path__idx ON commons.data_github_doc USING btree (repo_id, active, path);


--
-- Name: data_github_doc__vector__vchord_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_github_doc__vector__vchord_idx ON commons.data_github_doc USING vchordrq (vector public.rabitq8_l2_ops) WITH (options='
    [build.internal]
    lists = [512]
    build_threads = 4
    spherical_centroids = false
', probes='128') WHERE (vector IS NOT NULL);


--
-- Name: data_github_repo__enabled_updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_github_repo__enabled_updated_at__idx ON commons.data_github_repo USING btree (enabled, updated_at);


--
-- Name: sys_hamster_runs__dataset_recorded_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_hamster_runs__dataset_recorded_at__idx ON commons.sys_hamster_runs USING btree (dataset, recorded_at DESC);


--
-- Name: sys_hamster_runs__worker_recorded_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_hamster_runs__worker_recorded_at__idx ON commons.sys_hamster_runs USING btree (worker, recorded_at DESC);


--
-- Name: data_github_doc__search__gin_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_github_doc__search__gin_idx ON commons.data_github_doc USING gin (to_tsvector('english'::regconfig, ((COALESCE(title, ''::text) || ' '::text) || COALESCE(content_preview, ''::text)))) WHERE (active = true);


--
-- Name: data_policy_ca__cutoff_desc__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__cutoff_desc__idx ON commons.data_policy_ca USING btree (COALESCE(as_of_date, effective_from,
CASE
    WHEN (publish_date IS NULL) THEN NULL::date
    ELSE make_date((publish_date / 10000), ((publish_date / 100) % 100), (publish_date % 100))
END, authored_at) DESC);


--
-- Name: data_policy_ca__id_include_extracted_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__id_include_extracted_at__idx ON commons.data_policy_ca USING btree (id) INCLUDE (extracted_at);


--
-- Name: data_policy_ca__issuing_body_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__issuing_body_id__idx ON commons.data_policy_ca USING btree (issuing_body_id);


--
-- Name: data_policy_ca__jurisdiction_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__jurisdiction_id__idx ON commons.data_policy_ca USING btree (jurisdiction_id);


--
-- Name: data_policy_ca__origin_source_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__origin_source_id__idx ON commons.data_policy_ca USING btree (origin_source_id);


--
-- Name: data_policy_ca__publish_date__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__publish_date__idx ON commons.data_policy_ca USING btree (publish_date);


--
-- Name: data_policy_ca__title_description__field_aware_bm25_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca__title_description__field_aware_bm25_idx ON commons.data_policy_ca USING psql_bm25s (title, description) WITH (field_aware='true', consistency=eventual) WHERE ((btrim(COALESCE(title, ''::text)) <> ''::text) OR (btrim(COALESCE(description, ''::text)) <> ''::text));


--
-- Name: data_policy_ca_chunks__content__bm25_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca_chunks__content__bm25_idx ON commons.data_policy_ca_chunks USING psql_bm25s (content) WITH (consistency=eventual, text_lowercase='true', text_stem_english='false', text_fold_diacritics='true') WHERE (btrim(COALESCE(content, ''::text)) <> ''::text);


--
-- Name: data_policy_ca_chunks__content_chars__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca_chunks__content_chars__idx ON commons.data_policy_ca_chunks USING btree (content_chars);


--
-- Name: data_policy_ca_chunks__policy_ca_doc_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca_chunks__policy_ca_doc_id__idx ON commons.data_policy_ca_chunks USING btree (policy_ca_doc_id);


--
-- Name: data_policy_ca_chunks__source_slug_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca_chunks__source_slug_id__idx ON commons.data_policy_ca_chunks USING btree (source_slug, id);


--
-- Name: data_policy_ca_chunks__vector__vchord_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_ca_chunks__vector__vchord_idx ON commons.data_policy_ca_chunks USING vchordrq (vector public.rabitq8_l2_ops) WITH (options='
    [build.internal]
    lists = [9000]
    build_threads = 4
    spherical_centroids = false
', probes='128');


--
-- Name: data_policy_issuing_body__jurisdiction_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_issuing_body__jurisdiction_id__idx ON commons.data_policy_issuing_body USING btree (jurisdiction_id);


--
-- Name: data_policy_jurisdiction__parent_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_jurisdiction__parent_id__idx ON commons.data_policy_jurisdiction USING btree (parent_id);


--
-- Name: data_policy_jurisdiction__parent_id_path_label__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_policy_jurisdiction__parent_id_path_label__uidx ON commons.data_policy_jurisdiction USING btree (COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'::uuid), path_label);


--
-- Name: data_policy_jurisdiction__path__gist_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_jurisdiction__path__gist_idx ON commons.data_policy_jurisdiction USING gist (jurisdiction_path);


--
-- Name: data_policy_source__issuing_body_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_source__issuing_body_id__idx ON commons.data_policy_source USING btree (issuing_body_id);


--
-- Name: data_policy_source__jurisdiction_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_policy_source__jurisdiction_id__idx ON commons.data_policy_source USING btree (jurisdiction_id);


--
-- Name: data_pubmed__article_uuid__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__article_uuid__idx ON commons.data_pubmed USING btree (article_uuid);


--
-- Name: data_pubmed__categories_text__trgm_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__categories_text__trgm_idx ON commons.data_pubmed USING gin ((commons.text_array_to_search_text(categories)) public.gin_trgm_ops) WHERE (cardinality(categories) > 0);


--
-- Name: data_pubmed__journal_title__trgm_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__journal_title__trgm_idx ON commons.data_pubmed USING gin (((journal_title)::text) public.gin_trgm_ops) WHERE (journal_title IS NOT NULL);


--
-- Name: data_pubmed__nlm_ta__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__nlm_ta__idx ON commons.data_pubmed USING btree (nlm_ta);


--
-- Name: data_pubmed__publish_date__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__publish_date__idx ON commons.data_pubmed USING btree (publish_date);


--
-- Name: data_pubmed__publish_date__pmcid__include_updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__publish_date__pmcid__include_updated_at__idx ON commons.data_pubmed USING btree (publish_date, pmcid) INCLUDE (updated_at) WHERE (publish_date > 0);


--
-- Name: data_pubmed__title_abstract__field_aware_bm25_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__title_abstract__field_aware_bm25_idx ON commons.data_pubmed USING psql_bm25s (title, abstract) WITH (field_aware='true', consistency=eventual) WHERE ((btrim(COALESCE(title, ''::text)) <> ''::text) OR (btrim(COALESCE(abstract, ''::text)) <> ''::text));


--
-- Name: data_pubmed__updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__updated_at__idx ON commons.data_pubmed USING btree (updated_at);


--
-- Name: data_pubmed__vector__vchord_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed__vector__vchord_idx ON commons.data_pubmed USING vchordrq (vector public.rabitq8_l2_ops) WITH (options='
    [build.internal]
    lists = [15000]
    build_threads = 4
    spherical_centroids = false
', probes='128') WHERE (vector IS NOT NULL);


--
-- Name: data_pubmed_citation__doi__by_pmcid__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed_citation__doi__by_pmcid__idx ON commons.data_pubmed_citation USING btree (doi, by_pmcid) WHERE (doi IS NOT NULL);


--
-- Name: data_pubmed_citation__doi__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_pubmed_citation__doi__uidx ON commons.data_pubmed_citation USING btree (by_pmcid, doi) WHERE (doi IS NOT NULL);


--
-- Name: data_pubmed_citation__pmcid__by_pmcid__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed_citation__pmcid__by_pmcid__idx ON commons.data_pubmed_citation USING btree (pmcid, by_pmcid) WHERE (pmcid IS NOT NULL);


--
-- Name: data_pubmed_citation__pmcid__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_pubmed_citation__pmcid__uidx ON commons.data_pubmed_citation USING btree (by_pmcid, pmcid) WHERE (pmcid IS NOT NULL);


--
-- Name: data_pubmed_citation__pmid__by_pmcid__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed_citation__pmid__by_pmcid__idx ON commons.data_pubmed_citation USING btree (pmid, by_pmcid) WHERE (pmid IS NOT NULL);


--
-- Name: data_pubmed_citation__pmid__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX data_pubmed_citation__pmid__uidx ON commons.data_pubmed_citation USING btree (by_pmcid, pmid) WHERE (pmid IS NOT NULL);


--
-- Name: data_pubmed_journals__title__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX data_pubmed_journals__title__idx ON commons.data_pubmed_journals USING btree (title);


--
-- Name: sys_cache__query__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX sys_cache__query__uidx ON commons.sys_cache USING btree (query);


--
-- Name: sys_cache__touched_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_cache__touched_at__idx ON commons.sys_cache USING btree (touched_at);


--
-- Name: sys_chunks__chunk_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__chunk_id__idx ON commons.sys_chunks USING btree (chunk_id);


--
-- Name: sys_chunks__content__bm25_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__content__bm25_idx ON commons.sys_chunks USING psql_bm25s (content) WITH (consistency=eventual, text_lowercase='true', text_stem_english='false', text_fold_diacritics='true') WHERE (btrim(COALESCE(content, ''::text)) <> ''::text);


--
-- Name: sys_chunks__document_id__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__document_id__idx ON commons.sys_chunks USING btree (document_id);


--
-- Name: sys_chunks__document_id_content_hash__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__document_id_content_hash__idx ON commons.sys_chunks USING btree (document_id, content_hash);


--
-- Name: sys_chunks__document_id_chunk_id__uidx; Type: INDEX; Schema: commons; Owner: -
--

CREATE UNIQUE INDEX sys_chunks__document_id_chunk_id__uidx ON commons.sys_chunks USING btree (document_id, chunk_id);


--
-- Name: sys_chunks__updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__updated_at__idx ON commons.sys_chunks USING btree (updated_at);


--
-- Name: sys_chunks__vector__vchord_idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_chunks__vector__vchord_idx ON commons.sys_chunks USING vchordrq (vector public.rabitq8_l2_ops) WITH (options='
    [build.internal]
    lists = [512]
    build_threads = 4
    spherical_centroids = false
', probes='128');


--
-- Name: sys_md_queue__dataset_priority_requested__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_md_queue__dataset_priority_requested__idx ON commons.sys_md_queue USING btree (dataset, priority, requested_at);


--
-- Name: sys_oai__completed__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_oai__completed__idx ON commons.sys_oai USING btree (completed);


--
-- Name: sys_oai__cursor_date__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_oai__cursor_date__idx ON commons.sys_oai USING btree (cursor_date);


--
-- Name: sys_oai__last_attempt_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_oai__last_attempt_at__idx ON commons.sys_oai USING btree (last_attempt_at);


--
-- Name: sys_oai__updated_at__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX sys_oai__updated_at__idx ON commons.sys_oai USING btree (updated_at);


--
-- Name: user_keys__active__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX user_keys__active__idx ON commons.user_keys USING btree (user_sub) WHERE (revoked_at IS NULL);


--
-- Name: user_keys__key_prefix__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX user_keys__key_prefix__idx ON commons.user_keys USING btree (key_prefix);


--
-- Name: user_keys__user_sub__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX user_keys__user_sub__idx ON commons.user_keys USING btree (user_sub);


--
-- Name: user_usage__period_start__idx; Type: INDEX; Schema: commons; Owner: -
--

CREATE INDEX user_usage__period_start__idx ON commons.user_usage USING btree (period_start);


--
-- Name: data_policy_ca_chunks chunk_content_chars_trg; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER chunk_content_chars_trg BEFORE INSERT OR UPDATE OF content ON commons.data_policy_ca_chunks FOR EACH ROW EXECUTE FUNCTION commons.set_chunk_content_chars();


--
-- Name: data_policy_ca_chunks chunk_set_slug_trg; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER chunk_set_slug_trg BEFORE INSERT ON commons.data_policy_ca_chunks FOR EACH ROW EXECUTE FUNCTION commons.set_chunk_source_slug();


--
-- Name: data_policy_ca_chunks data_policy_ca_chunks_updated_at_trg; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER data_policy_ca_chunks_updated_at_trg BEFORE UPDATE ON commons.data_policy_ca_chunks FOR EACH ROW EXECUTE FUNCTION commons.set_policy_ca_chunks_updated_at();


--
-- Name: data_policy_jurisdiction trg_block_data_policy_jurisdiction_reparent; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trg_block_data_policy_jurisdiction_reparent BEFORE UPDATE ON commons.data_policy_jurisdiction FOR EACH ROW WHEN (((new.parent_id IS DISTINCT FROM old.parent_id) OR (new.path_label IS DISTINCT FROM old.path_label))) EXECUTE FUNCTION commons.block_jurisdiction_reparent();


--
-- Name: data_policy_jurisdiction trg_set_data_policy_jurisdiction_path; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trg_set_data_policy_jurisdiction_path BEFORE INSERT ON commons.data_policy_jurisdiction FOR EACH ROW EXECUTE FUNCTION commons.set_jurisdiction_path();


--
-- Name: data_arxiv trg_touch_data_arxiv_updated_at; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trg_touch_data_arxiv_updated_at BEFORE UPDATE ON commons.data_arxiv FOR EACH ROW EXECUTE FUNCTION commons.touch_arxiv_updated_at();


--
-- Name: agent_sessions trig_touch_agent_sessions; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trig_touch_agent_sessions BEFORE UPDATE ON commons.agent_sessions FOR EACH ROW EXECUTE FUNCTION commons.touch_agent_sessions_updated_at();


--
-- Name: sys_chunks trig_touch_sys_chunks; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trig_touch_sys_chunks BEFORE UPDATE ON commons.sys_chunks FOR EACH ROW EXECUTE FUNCTION commons.touch_sys_chunks_updated_at();


--
-- Name: user_usage trig_touch_user_usage; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trig_touch_user_usage BEFORE UPDATE ON commons.user_usage FOR EACH ROW EXECUTE FUNCTION commons.touch_user_usage_updated_at();


--
-- Name: user_usage_limits trig_touch_user_usage_limits; Type: TRIGGER; Schema: commons; Owner: -
--

CREATE TRIGGER trig_touch_user_usage_limits BEFORE UPDATE ON commons.user_usage_limits FOR EACH ROW EXECUTE FUNCTION commons.touch_user_usage_updated_at();


--
-- Name: agent_history agent_history_session_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_history
    ADD CONSTRAINT agent_history_session_id_fkey FOREIGN KEY (session_id) REFERENCES commons.agent_sessions(session_id) ON DELETE CASCADE;


--
-- Name: data_github_doc data_github_doc_repo_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_github_doc
    ADD CONSTRAINT data_github_doc_repo_id_fkey FOREIGN KEY (repo_id) REFERENCES commons.data_github_repo(id) ON DELETE CASCADE;


--
-- Name: data_policy_ca_chunks data_policy_ca_chunks_policy_ca_doc_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca_chunks
    ADD CONSTRAINT data_policy_ca_chunks_policy_ca_doc_id_fkey FOREIGN KEY (policy_ca_doc_id) REFERENCES commons.data_policy_ca(id) ON DELETE CASCADE;


--
-- Name: data_policy_ca data_policy_ca_jurisdiction_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca
    ADD CONSTRAINT data_policy_ca_jurisdiction_id_fkey FOREIGN KEY (jurisdiction_id) REFERENCES commons.data_policy_jurisdiction(id);


--
-- Name: data_policy_ca data_policy_ca_origin_policy_source_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca
    ADD CONSTRAINT data_policy_ca_origin_policy_source_id_fkey FOREIGN KEY (origin_source_id) REFERENCES commons.data_policy_source(id);


--
-- Name: data_policy_ca data_policy_ca_policy_issuing_body_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_ca
    ADD CONSTRAINT data_policy_ca_policy_issuing_body_id_fkey FOREIGN KEY (issuing_body_id) REFERENCES commons.data_policy_issuing_body(id);


--
-- Name: data_policy_issuing_body data_policy_issuing_body_jurisdiction_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_issuing_body
    ADD CONSTRAINT data_policy_issuing_body_jurisdiction_id_fkey FOREIGN KEY (jurisdiction_id) REFERENCES commons.data_policy_jurisdiction(id);


--
-- Name: data_policy_jurisdiction data_policy_jurisdiction_parent_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_jurisdiction
    ADD CONSTRAINT data_policy_jurisdiction_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES commons.data_policy_jurisdiction(id);


--
-- Name: data_policy_source data_policy_source_jurisdiction_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_source
    ADD CONSTRAINT data_policy_source_jurisdiction_id_fkey FOREIGN KEY (jurisdiction_id) REFERENCES commons.data_policy_jurisdiction(id);


--
-- Name: data_policy_source data_policy_source_policy_issuing_body_id_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_policy_source
    ADD CONSTRAINT data_policy_source_policy_issuing_body_id_fkey FOREIGN KEY (issuing_body_id) REFERENCES commons.data_policy_issuing_body(id);


--
-- Name: data_pubmed data_pubmed_nlm_ta_fkey; Type: FK CONSTRAINT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_pubmed
    ADD CONSTRAINT data_pubmed_nlm_ta_fkey FOREIGN KEY (nlm_ta) REFERENCES commons.data_pubmed_journals(nlm_ta);


--
-- PostgreSQL database dump complete
--

\unrestrict ITKxu6BfgXSZYvGIFvodKJrhROYOSCGYbxmfuNILf4Bb7VP7A0pPatGGWPsrc3C
