-- Bootstrap the current II-Commons PostgreSQL schema.
-- Generated from AWS production ii_dev on 2026-04-24.
-- Run this on an empty database before loading corpus data.
-- Run scripts/bootstrap_commons_indexes.sql after data loading to build
-- constraints, foreign keys, and retrieval indexes.

CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS ltree;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS ii42;

--
-- PostgreSQL database dump
--

\restrict LCDCUUiEUY83HRfZ7BGKQvXMMh1V9j0sakIJTiSazOzaH7DEyaZCQ9tjfIffOjt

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

--
-- Name: commons; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA IF NOT EXISTS commons;


--
-- Name: binding_scope; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.binding_scope AS ENUM (
    'jurisdiction_wide',
    'sectoral',
    'site_specific',
    'programmatic',
    'unspecified'
);


--
-- Name: bindingness; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.bindingness AS ENUM (
    'binding',
    'persuasive',
    'informative',
    'unknown'
);


--
-- Name: canonical_authority; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.canonical_authority AS ENUM (
    'official',
    'mirror',
    'archive'
);


--
-- Name: doc_status; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.doc_status AS ENUM (
    'draft',
    'proposed',
    'adopted',
    'effective',
    'expired',
    'repealed',
    'superseded',
    'withdrawn',
    'unknown'
);


--
-- Name: instrument_type; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.instrument_type AS ENUM (
    'constitution',
    'statute',
    'treaty',
    'regulation',
    'administrative_code_section',
    'register_notice',
    'rulemaking_calendar',
    'bill',
    'committee_report',
    'hearing_transcript',
    'executive_order',
    'proclamation',
    'directive',
    'court_opinion',
    'order',
    'ag_opinion',
    'advisory_opinion',
    'guidance',
    'policy_manual',
    'budget',
    'appropriations_act',
    'audit_report',
    'sunset_review',
    'dataset',
    'other'
);


--
-- Name: issuing_body_kind; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.issuing_body_kind AS ENUM (
    'legislature',
    'executive',
    'agency',
    'court',
    'independent_office',
    'intl_org_body',
    'other'
);


--
-- Name: jurisdiction_kind; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.jurisdiction_kind AS ENUM (
    'country',
    'federal',
    'state_province',
    'territory',
    'municipality',
    'intl_org',
    'org_subunit'
);


--
-- Name: relation_type; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.relation_type AS ENUM (
    'amends',
    'repeals',
    'supersedes',
    'implements',
    'interprets',
    'cites',
    'related',
    'translation_of'
);


--
-- Name: source_access_method; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.source_access_method AS ENUM (
    'html',
    'pdf',
    'api',
    'ftp',
    'rss',
    'email',
    'manual',
    'other'
);


--
-- Name: source_role; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.source_role AS ENUM (
    'canonical',
    'mirror',
    'aggregator',
    'archive',
    'publisher',
    'unknown'
);


--
-- Name: version_event_kind; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.version_event_kind AS ENUM (
    'adopted',
    'effective',
    'sunset',
    'expired',
    'repealed',
    'suspended',
    'other'
);


--
-- Name: version_kind; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.version_kind AS ENUM (
    'consolidated_compilation',
    'amendatory',
    'notice',
    'introduced_printing',
    'decision',
    'publication',
    'other'
);


--
-- Name: workflow_status; Type: TYPE; Schema: commons; Owner: -
--

CREATE TYPE commons.workflow_status AS ENUM (
    'pending',
    'in_progress',
    'needs_review',
    'final',
    'superseded',
    'archived'
);


--
-- Name: block_jurisdiction_reparent(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.block_jurisdiction_reparent() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.parent_id IS DISTINCT FROM OLD.parent_id
       OR NEW.path_label IS DISTINCT FROM OLD.path_label THEN
        RAISE EXCEPTION 'commons.data_policy_jurisdiction parent_id/path_label are immutable; create a new node instead';
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: parse_pubmed_date(text); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.parse_pubmed_date(raw text) RETURNS TABLE(date_year integer, date_month integer, date_day integer, date_yyyymmdd integer, date_start date, date_end date)
    LANGUAGE plpgsql
    AS $$
DECLARE
    digits       text;
    y            int;
    m            int;
    d            int;
    base_date    date;
    last_day     date;
BEGIN
    IF raw IS NULL OR btrim(raw) = '' THEN
        RETURN;
    END IF;

    digits := regexp_replace(raw, '[^0-9]', '', 'g');

    IF digits IS NULL OR length(digits) < 4 THEN
        RETURN;
    END IF;

    digits := left(digits || '00000000', 8);

    y := substr(digits, 1, 4)::int;
    m := nullif(substr(digits, 5, 2)::int, 0);
    d := nullif(substr(digits, 7, 2)::int, 0);

    IF y < 1 OR y > 9999 THEN
        RETURN;
    END IF;

    IF m IS NULL THEN
        date_start    := make_date(y, 1, 1);
        date_end      := make_date(y, 12, 31);
        date_yyyymmdd := y * 10000;
    ELSE
        IF m < 1 OR m > 12 THEN
            RETURN;
        END IF;

        base_date := make_date(y, m, 1);
        last_day  := (date_trunc('month', base_date) + interval '1 month - 1 day')::date;

        IF d IS NULL THEN
            date_start    := base_date;
            date_end      := last_day;
            date_yyyymmdd := y * 10000 + m * 100;
        ELSE
            IF d > extract(day FROM last_day)::int THEN
                d := extract(day FROM last_day)::int;
            END IF;
            date_start    := make_date(y, m, d);
            date_end      := date_start;
            date_yyyymmdd := y * 10000 + m * 100 + d;
        END IF;
    END IF;

    RETURN QUERY SELECT y, m, d, date_yyyymmdd, date_start, date_end;
EXCEPTION
    WHEN others THEN
        RETURN;
END;
$$;


CREATE FUNCTION commons.text_array_to_search_text(input_values text[]) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$
        SELECT array_to_string(COALESCE(input_values, ARRAY[]::text[]), ' ')
    $$;


--
-- Name: set_chunk_content_chars(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.set_chunk_content_chars() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.content_chars := char_length(NEW.content);
    RETURN NEW;
END;
$$;


--
-- Name: set_chunk_source_slug(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.set_chunk_source_slug() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    corpus text;
    doc_id_column text;
    doc_table text;
    doc_id uuid;
    slug text;
BEGIN
    corpus := substring(TG_TABLE_NAME FROM '^data_policy_([a-z0-9_]+)_chunks$');
    IF corpus IS NULL THEN
        RAISE EXCEPTION 'unsupported policy chunk table %', TG_TABLE_NAME;
    END IF;

    doc_id_column := format('policy_%s_doc_id', corpus);
    doc_id := (to_jsonb(NEW) ->> doc_id_column)::uuid;
    IF doc_id IS NULL THEN
        RAISE EXCEPTION '% is required for %', doc_id_column, TG_TABLE_NAME;
    END IF;

    doc_table := format('data_policy_%s', corpus);
    EXECUTE format(
        'SELECT s.slug
           FROM commons.%I AS d
           LEFT JOIN commons.data_policy_source AS s
             ON s.id = d.origin_source_id
          WHERE d.id = $1',
        doc_table
    )
    INTO slug
    USING doc_id;

    IF slug IS NOT NULL THEN
        NEW.source_slug := slug;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: set_jurisdiction_path(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.set_jurisdiction_path() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    parent_path ltree;
BEGIN
    IF NEW.path_label IS NULL OR NEW.path_label = '' THEN
        RAISE EXCEPTION 'path_label is required';
    END IF;

    IF NEW.parent_id IS NULL THEN
        NEW.jurisdiction_path := NEW.path_label::ltree;
    ELSE
        SELECT jurisdiction_path
        INTO parent_path
        FROM commons.data_policy_jurisdiction
        WHERE id = NEW.parent_id;
        IF parent_path IS NULL THEN
            RAISE EXCEPTION 'parent_id % not found', NEW.parent_id;
        END IF;
        NEW.jurisdiction_path := parent_path || NEW.path_label::ltree;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: set_policy_ca_chunks_updated_at(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.set_policy_ca_chunks_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;


--
-- Name: touch_agent_sessions_updated_at(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.touch_agent_sessions_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
            BEGIN
                NEW.updated_at := clock_timestamp();
                RETURN NEW;
            END;
            $$;


--
-- Name: touch_arxiv_updated_at(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.touch_arxiv_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at := CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$;


--
-- Name: touch_sys_chunks_updated_at(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.touch_sys_chunks_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;


--
-- Name: touch_user_usage_updated_at(); Type: FUNCTION; Schema: commons; Owner: -
--

CREATE FUNCTION commons.touch_user_usage_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            NEW.updated_at := now();
            RETURN NEW;
        END;
        $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: agent_tasks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.agent_tasks (
    owner text NOT NULL,
    task_id text NOT NULL,
    context_id text NOT NULL,
    status integer,
    last_updated timestamp with time zone,
    task_data bytea NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: agent_history; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.agent_history (
    id bigint NOT NULL,
    session_id uuid NOT NULL,
    user_message text NOT NULL,
    agent_message text NOT NULL,
    token integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: agent_history_id_seq; Type: SEQUENCE; Schema: commons; Owner: -
--

CREATE SEQUENCE commons.agent_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: agent_history_id_seq; Type: SEQUENCE OWNED BY; Schema: commons; Owner: -
--

ALTER SEQUENCE commons.agent_history_id_seq OWNED BY commons.agent_history.id;


--
-- Name: agent_sessions; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.agent_sessions (
    id bigint NOT NULL,
    session_id uuid NOT NULL,
    topic public.citext NOT NULL,
    token integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT agent_sessions_topic_length_check CHECK ((char_length((topic)::text) <= 140))
);


--
-- Name: agent_sessions_id_seq; Type: SEQUENCE; Schema: commons; Owner: -
--

CREATE SEQUENCE commons.agent_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: agent_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: commons; Owner: -
--

ALTER SEQUENCE commons.agent_sessions_id_seq OWNED BY commons.agent_sessions.id;


--
-- Name: data_arxiv; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_arxiv (
    id public.citext CONSTRAINT data_arxiv_paper_id_not_null NOT NULL,
    authors text[] DEFAULT ARRAY[]::text[] NOT NULL,
    title text NOT NULL,
    comments text DEFAULT ''::text NOT NULL,
    journal_ref text DEFAULT ''::text NOT NULL,
    doi text DEFAULT ''::text NOT NULL,
    report_no text DEFAULT ''::text NOT NULL,
    categories text[] DEFAULT ARRAY[]::text[] NOT NULL,
    license text DEFAULT ''::text NOT NULL,
    abstract text DEFAULT ''::text NOT NULL,
    citation_count integer,
    ads_bibcode text,
    publish_date integer NOT NULL,
    orgs_ror text[] DEFAULT ARRAY[]::text[] NOT NULL,
    orgs_nk text[] DEFAULT ARRAY[]::text[] NOT NULL,
    introduction text DEFAULT ''::text NOT NULL,
    submitter text DEFAULT ''::text NOT NULL,
    version smallint DEFAULT 1 NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    organizations text DEFAULT ''::text NOT NULL,
    CONSTRAINT data_arxiv_categories_no_blank_items CHECK (((array_position(categories, ''::text) IS NULL) AND (array_to_string(categories, ''::text) !~ '\s'::text))),
    CONSTRAINT data_arxiv_categories_no_null_items CHECK ((array_position(categories, NULL::text) IS NULL)),
    CONSTRAINT data_arxiv_categories_nonempty CHECK ((cardinality(categories) > 0)),
    CONSTRAINT data_arxiv_orgs_nk_no_blank_items CHECK (((array_position(orgs_nk, ''::text) IS NULL) AND (array_to_string(orgs_nk, ''::text) !~ '\s'::text))),
    CONSTRAINT data_arxiv_orgs_nk_no_null_items CHECK ((array_position(orgs_nk, NULL::text) IS NULL)),
    CONSTRAINT data_arxiv_orgs_ror_no_blank_items CHECK (((array_position(orgs_ror, ''::text) IS NULL) AND (array_to_string(orgs_ror, ''::text) !~ '\s'::text))),
    CONSTRAINT data_arxiv_orgs_ror_no_null_items CHECK ((array_position(orgs_ror, NULL::text) IS NULL)),
    CONSTRAINT data_arxiv_publish_date_valid CHECK (((publish_date IS NOT NULL) AND ((publish_date >= 19000000) AND (publish_date <= 21001231)) AND ((((publish_date / 100) % 100) >= 0) AND (((publish_date / 100) % 100) <= 12)) AND (((publish_date % 100) >= 0) AND ((publish_date % 100) <= 31)))),
    CONSTRAINT data_arxiv_version_positive CHECK ((version >= 1))
);


--
-- Name: COLUMN data_arxiv.id; Type: COMMENT; Schema: commons; Owner: -
--

COMMENT ON COLUMN commons.data_arxiv.id IS 'Native arXiv paper identifier. Stored as citext for case-insensitive lookup.';


--
-- Name: COLUMN data_arxiv.orgs_ror; Type: COMMENT; Schema: commons; Owner: -
--

COMMENT ON COLUMN commons.data_arxiv.orgs_ror IS 'Array of ROR org IDs (e.g., "ror:05rex1605").';


--
-- Name: COLUMN data_arxiv.orgs_nk; Type: COMMENT; Schema: commons; Owner: -
--

COMMENT ON COLUMN commons.data_arxiv.orgs_nk IS 'Array of NK org IDs (e.g., "nk:04675e24f406").';


--
-- Name: data_arxiv_organizations; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_arxiv_organizations (
    id bigint NOT NULL,
    ror_id character varying,
    nk_id character varying,
    name text NOT NULL,
    country character varying,
    brand_id character varying,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: data_arxiv_organizations_id_seq; Type: SEQUENCE; Schema: commons; Owner: -
--

CREATE SEQUENCE commons.data_arxiv_organizations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: data_arxiv_organizations_id_seq; Type: SEQUENCE OWNED BY; Schema: commons; Owner: -
--

ALTER SEQUENCE commons.data_arxiv_organizations_id_seq OWNED BY commons.data_arxiv_organizations.id;


--
-- Name: data_policy_ca; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_ca (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    jurisdiction_id uuid NOT NULL,
    issuing_body_id uuid,
    instrument commons.instrument_type NOT NULL,
    binding commons.bindingness NOT NULL,
    binding_scope commons.binding_scope DEFAULT 'unspecified'::commons.binding_scope NOT NULL,
    title text,
    canonical_citation text,
    canonical_key text NOT NULL,
    work_language text DEFAULT 'en'::text NOT NULL,
    description text,
    work_created_at timestamp with time zone DEFAULT now() NOT NULL,
    work_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin_source_id uuid,
    status commons.doc_status DEFAULT 'unknown'::commons.doc_status NOT NULL,
    kind commons.version_kind DEFAULT 'other'::commons.version_kind NOT NULL,
    workflow_status commons.workflow_status,
    version_label text,
    authored_at date,
    effective_from date,
    effective_to date,
    as_of_date date,
    version_language text,
    is_consolidated boolean DEFAULT false NOT NULL,
    is_amendment boolean DEFAULT false NOT NULL,
    notes text,
    version_created_at timestamp with time zone DEFAULT now() NOT NULL,
    version_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    extractor text NOT NULL,
    extractor_version text,
    extracted_at timestamp with time zone DEFAULT now() NOT NULL,
    language text DEFAULT 'en'::text NOT NULL,
    quality jsonb DEFAULT '{}'::jsonb NOT NULL,
    text_sha256 bytea NOT NULL,
    text_content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    publish_date integer,
    CONSTRAINT data_policy_ca_effective_window_check CHECK (((effective_from IS NULL) OR (effective_to IS NULL) OR (effective_to > effective_from))),
    CONSTRAINT data_policy_ca_kind_flags_check CHECK (((NOT (is_consolidated AND is_amendment)) AND ((NOT is_consolidated) OR (kind = 'consolidated_compilation'::commons.version_kind)) AND ((NOT is_amendment) OR (kind = 'amendatory'::commons.version_kind)) AND ((kind <> 'consolidated_compilation'::commons.version_kind) OR is_consolidated) AND ((kind <> 'amendatory'::commons.version_kind) OR is_amendment))),
    CONSTRAINT data_policy_ca_publish_date_valid CHECK (((publish_date IS NULL) OR ((publish_date >= 17000100) AND (publish_date <= 21001231) AND ((((publish_date / 100) % 100) >= 1) AND (((publish_date / 100) % 100) <= 12)) AND (((publish_date % 100) >= 1) AND ((publish_date % 100) <= 31)) AND ((publish_date % 100) <= (EXTRACT(day FROM (make_date((publish_date / 10000), ((publish_date / 100) % 100), 1) + '1 mon -1 days'::interval)))::integer)))),
    CONSTRAINT data_policy_ca_text_sha256_check CHECK ((octet_length(text_sha256) = 32))
);


--
-- Name: data_policy_ca_chunks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_ca_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    policy_ca_doc_id uuid CONSTRAINT data_policy_ca_chunks_doc_text_id_not_null NOT NULL,
    ordinal integer NOT NULL,
    char_start integer,
    char_end integer,
    heading_path text,
    content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_slug text,
    content_chars integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);

--
-- Name: data_policy_tx; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_tx (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    jurisdiction_id uuid NOT NULL,
    issuing_body_id uuid,
    instrument commons.instrument_type NOT NULL,
    binding commons.bindingness NOT NULL,
    binding_scope commons.binding_scope DEFAULT 'unspecified'::commons.binding_scope NOT NULL,
    title text,
    canonical_citation text,
    canonical_key text NOT NULL,
    work_language text DEFAULT 'en'::text NOT NULL,
    description text,
    work_created_at timestamp with time zone DEFAULT now() NOT NULL,
    work_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin_source_id uuid,
    status commons.doc_status DEFAULT 'unknown'::commons.doc_status NOT NULL,
    kind commons.version_kind DEFAULT 'other'::commons.version_kind NOT NULL,
    workflow_status commons.workflow_status,
    version_label text,
    authored_at date,
    effective_from date,
    effective_to date,
    as_of_date date,
    version_language text,
    is_consolidated boolean DEFAULT false NOT NULL,
    is_amendment boolean DEFAULT false NOT NULL,
    notes text,
    version_created_at timestamp with time zone DEFAULT now() NOT NULL,
    version_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    extractor text NOT NULL,
    extractor_version text,
    extracted_at timestamp with time zone DEFAULT now() NOT NULL,
    language text DEFAULT 'en'::text NOT NULL,
    quality jsonb DEFAULT '{}'::jsonb NOT NULL,
    text_sha256 bytea NOT NULL,
    text_content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    publish_date integer,
    CONSTRAINT data_policy_tx_effective_window_check CHECK (((effective_from IS NULL) OR (effective_to IS NULL) OR (effective_to > effective_from))),
    CONSTRAINT data_policy_tx_kind_flags_check CHECK (((NOT (is_consolidated AND is_amendment)) AND ((NOT is_consolidated) OR (kind = 'consolidated_compilation'::commons.version_kind)) AND ((NOT is_amendment) OR (kind = 'amendatory'::commons.version_kind)) AND ((kind <> 'consolidated_compilation'::commons.version_kind) OR is_consolidated) AND ((kind <> 'amendatory'::commons.version_kind) OR is_amendment))),
    CONSTRAINT data_policy_tx_publish_date_valid CHECK (((publish_date IS NULL) OR ((publish_date >= 17000100) AND (publish_date <= 21001231) AND ((((publish_date / 100) % 100) >= 1) AND (((publish_date / 100) % 100) <= 12)) AND (((publish_date % 100) >= 1) AND ((publish_date % 100) <= 31)) AND ((publish_date % 100) <= (EXTRACT(day FROM (make_date((publish_date / 10000), ((publish_date / 100) % 100), 1) + '1 mon -1 days'::interval)))::integer)))),
    CONSTRAINT data_policy_tx_text_sha256_check CHECK ((octet_length(text_sha256) = 32))
);


--
-- Name: data_policy_tx_chunks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_tx_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    policy_tx_doc_id uuid CONSTRAINT data_policy_tx_chunks_policy_tx_doc_id_not_null NOT NULL,
    ordinal integer NOT NULL,
    char_start integer,
    char_end integer,
    heading_path text,
    content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_slug text,
    content_chars integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: data_policy_wa; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_wa (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    jurisdiction_id uuid NOT NULL,
    issuing_body_id uuid,
    instrument commons.instrument_type NOT NULL,
    binding commons.bindingness NOT NULL,
    binding_scope commons.binding_scope DEFAULT 'unspecified'::commons.binding_scope NOT NULL,
    title text,
    canonical_citation text,
    canonical_key text NOT NULL,
    work_language text DEFAULT 'en'::text NOT NULL,
    description text,
    work_created_at timestamp with time zone DEFAULT now() NOT NULL,
    work_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin_source_id uuid,
    status commons.doc_status DEFAULT 'unknown'::commons.doc_status NOT NULL,
    kind commons.version_kind DEFAULT 'other'::commons.version_kind NOT NULL,
    workflow_status commons.workflow_status,
    version_label text,
    authored_at date,
    effective_from date,
    effective_to date,
    as_of_date date,
    version_language text,
    is_consolidated boolean DEFAULT false NOT NULL,
    is_amendment boolean DEFAULT false NOT NULL,
    notes text,
    version_created_at timestamp with time zone DEFAULT now() NOT NULL,
    version_extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    extractor text NOT NULL,
    extractor_version text,
    extracted_at timestamp with time zone DEFAULT now() NOT NULL,
    language text DEFAULT 'en'::text NOT NULL,
    quality jsonb DEFAULT '{}'::jsonb NOT NULL,
    text_sha256 bytea NOT NULL,
    text_content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    publish_date integer,
    CONSTRAINT data_policy_wa_effective_window_check CHECK (((effective_from IS NULL) OR (effective_to IS NULL) OR (effective_to > effective_from))),
    CONSTRAINT data_policy_wa_kind_flags_check CHECK (((NOT (is_consolidated AND is_amendment)) AND ((NOT is_consolidated) OR (kind = 'consolidated_compilation'::commons.version_kind)) AND ((NOT is_amendment) OR (kind = 'amendatory'::commons.version_kind)) AND ((kind <> 'consolidated_compilation'::commons.version_kind) OR is_consolidated) AND ((kind <> 'amendatory'::commons.version_kind) OR is_amendment))),
    CONSTRAINT data_policy_wa_publish_date_valid CHECK (((publish_date IS NULL) OR ((publish_date >= 17000100) AND (publish_date <= 21001231) AND ((((publish_date / 100) % 100) >= 1) AND (((publish_date / 100) % 100) <= 12)) AND (((publish_date % 100) >= 1) AND ((publish_date % 100) <= 31)) AND ((publish_date % 100) <= (EXTRACT(day FROM (make_date((publish_date / 10000), ((publish_date / 100) % 100), 1) + '1 mon -1 days'::interval)))::integer)))),
    CONSTRAINT data_policy_wa_text_sha256_check CHECK ((octet_length(text_sha256) = 32))
);


--
-- Name: data_policy_wa_chunks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_wa_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    policy_wa_doc_id uuid CONSTRAINT data_policy_wa_chunks_policy_wa_doc_id_not_null NOT NULL,
    ordinal integer NOT NULL,
    char_start integer,
    char_end integer,
    heading_path text,
    content text NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    source_slug text,
    content_chars integer,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: data_policy_issuing_body; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_issuing_body (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    jurisdiction_id uuid,
    kind commons.issuing_body_kind DEFAULT 'other'::commons.issuing_body_kind NOT NULL,
    name text NOT NULL,
    short_name text,
    external_ids jsonb DEFAULT '{}'::jsonb NOT NULL,
    notes text,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: data_policy_jurisdiction; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_jurisdiction (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    parent_id uuid,
    kind commons.jurisdiction_kind NOT NULL,
    path_label text NOT NULL,
    code text NOT NULL,
    code_canonical text NOT NULL,
    code_aliases text[] DEFAULT '{}'::text[] NOT NULL,
    name text NOT NULL,
    iso3166_1 text,
    iso3166_2 text,
    jurisdiction_path public.ltree NOT NULL,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT chk_data_policy_jurisdiction_alias_not_self CHECK ((array_position(code_aliases, code) IS NULL)),
    CONSTRAINT chk_data_policy_jurisdiction_path_label CHECK ((path_label ~ '^[A-Za-z0-9_]+$'::text))
);


--
-- Name: data_policy_source; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_policy_source (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    jurisdiction_id uuid,
    issuing_body_id uuid,
    name text NOT NULL,
    role commons.source_role DEFAULT 'unknown'::commons.source_role NOT NULL,
    slug text,
    access_method commons.source_access_method NOT NULL,
    homepage_url text,
    default_language text DEFAULT 'en'::text NOT NULL,
    license text,
    notes text,
    extras jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: data_pubmed; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_pubmed (
    article_uuid uuid DEFAULT gen_random_uuid() NOT NULL,
    pmid bigint,
    pmcid bigint NOT NULL,
    doi text,
    publisher_id_raw text,
    article_type_raw text,
    title text NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP CONSTRAINT data_pubmed_ingest_ts_not_null NOT NULL,
    checksum_sha256 text,
    dates_json jsonb,
    subjects jsonb,
    copyright_statement text,
    copyright_year text,
    license_text text,
    license_href text,
    license_type text,
    holder text,
    permissions_extras jsonb,
    stored_files_json jsonb,
    processing_status text,
    funding_statements text[],
    funders_json jsonb,
    self_uris_json jsonb,
    supplementary_json jsonb,
    isbn character varying,
    abstract text,
    introduction text,
    reference_count integer DEFAULT 0 NOT NULL,
    authors text[] DEFAULT ARRAY[]::text[] NOT NULL,
    publish_date integer NOT NULL,
    publish_date_start_bound integer GENERATED ALWAYS AS (
        CASE
            WHEN ((publish_date / 100) % 100) = 0
                THEN (publish_date / 10000) * 10000 + 101
            WHEN (publish_date % 100) = 0
                THEN (publish_date / 100) * 100 + 1
            ELSE publish_date
        END
    ) STORED,
    publish_date_end_bound integer GENERATED ALWAYS AS (
        CASE
            WHEN ((publish_date / 100) % 100) = 0
                THEN (publish_date / 10000) * 10000 + 1231
            WHEN (publish_date % 100) = 0
                THEN (publish_date / 100) * 100 + 31
            ELSE publish_date
        END
    ) STORED,
    publish_date_has_day boolean GENERATED ALWAYS AS (
        (publish_date % 100) <> 0
    ) STORED,
    nlm_ta public.citext,
    journal_title public.citext,
    categories text[] DEFAULT ARRAY[]::text[] NOT NULL,
    open_access boolean DEFAULT false NOT NULL,
    citation_count integer DEFAULT 0 NOT NULL,
    citation_score real DEFAULT 0 NOT NULL,
    impact_score real DEFAULT 0 NOT NULL,
    impact_meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT data_pubmed_publish_date_valid CHECK (((publish_date IS NOT NULL) AND ((publish_date >= 17000100) AND (publish_date <= 21001231)) AND ((((publish_date / 100) % 100) >= 0) AND (((publish_date / 100) % 100) <= 12)) AND (((publish_date % 100) >= 0) AND ((publish_date % 100) <= 31)) AND (NOT ((((publish_date / 100) % 100) = 0) AND ((publish_date % 100) <> 0))) AND (((publish_date % 100) = 0) OR ((((publish_date / 100) % 100) >= 1) AND (((publish_date / 100) % 100) <= 12) AND ((publish_date % 100) <= (EXTRACT(day FROM (make_date((publish_date / 10000), ((publish_date / 100) % 100), 1) + '1 mon -1 days'::interval)))::integer)))))
);


--
-- Name: data_pubmed_citation; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_pubmed_citation (
    by_pmcid bigint NOT NULL,
    pmcid bigint,
    pmid bigint,
    doi text,
    CONSTRAINT data_pubmed_citation_has_target CHECK (((pmcid IS NOT NULL) OR (pmid IS NOT NULL) OR (doi IS NOT NULL)))
);


--
-- Name: data_pubmed_journals; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.data_pubmed_journals (
    nlm_ta public.citext NOT NULL,
    title text,
    issn_epub text,
    issn_ppub text,
    publisher_id text
);


--
-- Name: sys_cache; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_cache (
    id integer NOT NULL,
    query public.citext NOT NULL,
    result jsonb NOT NULL,
    touched_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sys_cache_id_seq; Type: SEQUENCE; Schema: commons; Owner: -
--

CREATE SEQUENCE commons.sys_cache_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: sys_cache_id_seq; Type: SEQUENCE OWNED BY; Schema: commons; Owner: -
--

ALTER SEQUENCE commons.sys_cache_id_seq OWNED BY commons.sys_cache.id;


--
-- Name: sys_chunks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_chunks (
    id bigint NOT NULL,
    document_id text NOT NULL,
    chunk_id integer NOT NULL,
    content text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sys_chunks_id_seq; Type: SEQUENCE; Schema: commons; Owner: -
--

ALTER TABLE commons.sys_chunks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME commons.sys_chunks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: sys_locks; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_locks (
    lock_key text NOT NULL,
    next_allowed_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    last_acquired_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    last_error_at timestamp with time zone,
    last_error_message text,
    last_owner text
);


--
-- Name: sys_worker_claims; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_worker_claims (
    task_key text NOT NULL,
    task_type text NOT NULL,
    worker_id uuid NOT NULL,
    claimed_until timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    CONSTRAINT sys_worker_claims_task_key_nonempty CHECK ((btrim(task_key) <> ''::text)),
    CONSTRAINT sys_worker_claims_task_type_nonempty CHECK ((btrim(task_type) <> ''::text))
);


--
-- Name: sys_md_queue; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_md_queue (
    unified_id text NOT NULL,
    dataset text NOT NULL,
    requested_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL,
    priority integer DEFAULT 0 NOT NULL,
    CONSTRAINT sys_md_queue_dataset_nonempty CHECK ((btrim(dataset) <> ''::text)),
    CONSTRAINT sys_md_queue_priority_nonnegative CHECK ((priority >= 0)),
    CONSTRAINT sys_md_queue_unified_id_nonempty CHECK ((btrim(unified_id) <> ''::text))
);


--
-- Name: sys_oai; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.sys_oai (
    worker text NOT NULL,
    cursor_date date NOT NULL,
    resumption_token text,
    completed boolean DEFAULT false NOT NULL,
    last_attempt_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP NOT NULL
);


--
-- Name: user_keys; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.user_keys (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_sub text NOT NULL,
    key_prefix character varying(32) NOT NULL,
    key_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    CONSTRAINT user_keys_revoked_after_created CHECK (((revoked_at IS NULL) OR (revoked_at >= created_at)))
);


--
-- Name: user_usage; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.user_usage (
    user_sub text NOT NULL,
    period_start date NOT NULL,
    search_requests integer DEFAULT 0 NOT NULL,
    search_tokens bigint DEFAULT 0 NOT NULL,
    a2a_messages integer DEFAULT 0 NOT NULL,
    a2a_tokens bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT user_usage_a2a_messages_nonnegative CHECK ((a2a_messages >= 0)),
    CONSTRAINT user_usage_a2a_tokens_nonnegative CHECK ((a2a_tokens >= 0)),
    CONSTRAINT user_usage_search_requests_nonnegative CHECK ((search_requests >= 0)),
    CONSTRAINT user_usage_search_tokens_nonnegative CHECK ((search_tokens >= 0))
);


--
-- Name: user_usage_limits; Type: TABLE; Schema: commons; Owner: -
--

CREATE TABLE commons.user_usage_limits (
    user_sub text NOT NULL,
    plan_code text DEFAULT 'free'::text NOT NULL,
    search_request_limit integer,
    search_token_limit bigint,
    a2a_message_limit integer,
    a2a_token_limit bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT user_usage_limits_a2a_message_limit_positive CHECK (((a2a_message_limit IS NULL) OR (a2a_message_limit >= 0))),
    CONSTRAINT user_usage_limits_a2a_token_limit_positive CHECK (((a2a_token_limit IS NULL) OR (a2a_token_limit >= 0))),
    CONSTRAINT user_usage_limits_search_request_limit_positive CHECK (((search_request_limit IS NULL) OR (search_request_limit >= 0))),
    CONSTRAINT user_usage_limits_search_token_limit_positive CHECK (((search_token_limit IS NULL) OR (search_token_limit >= 0)))
);


--
-- Name: agent_history id; Type: DEFAULT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_history ALTER COLUMN id SET DEFAULT nextval('commons.agent_history_id_seq'::regclass);


--
-- Name: agent_sessions id; Type: DEFAULT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.agent_sessions ALTER COLUMN id SET DEFAULT nextval('commons.agent_sessions_id_seq'::regclass);


--
-- Name: data_arxiv_organizations id; Type: DEFAULT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.data_arxiv_organizations ALTER COLUMN id SET DEFAULT nextval('commons.data_arxiv_organizations_id_seq'::regclass);


--
-- Name: sys_cache id; Type: DEFAULT; Schema: commons; Owner: -
--

ALTER TABLE ONLY commons.sys_cache ALTER COLUMN id SET DEFAULT nextval('commons.sys_cache_id_seq'::regclass);


--
-- PostgreSQL database dump complete
--

\unrestrict LCDCUUiEUY83HRfZ7BGKQvXMMh1V9j0sakIJTiSazOzaH7DEyaZCQ9tjfIffOjt

-- All policy corpora share the same flattened document/chunk contract.
-- Data import and II42 construction remain separate administrative phases.
DO $policy_schema$
DECLARE
    corpus text;
BEGIN
    FOREACH corpus IN ARRAY ARRAY[
        'fl','miami','miami_dade','us','sg','uk','kz','eaeu','eu','unsc'
    ] LOOP
        EXECUTE format('CREATE TABLE commons.%I '
            '(LIKE commons.data_policy_ca INCLUDING DEFAULTS INCLUDING CONSTRAINTS)',
            'data_policy_'||corpus);
        EXECUTE format('CREATE TABLE commons.%I '
            '(LIKE commons.data_policy_ca_chunks INCLUDING DEFAULTS INCLUDING CONSTRAINTS)',
            'data_policy_'||corpus||'_chunks');
        EXECUTE format('ALTER TABLE commons.%I RENAME COLUMN policy_ca_doc_id TO %I',
            'data_policy_'||corpus||'_chunks','policy_'||corpus||'_doc_id');
    END LOOP;
END
$policy_schema$;
