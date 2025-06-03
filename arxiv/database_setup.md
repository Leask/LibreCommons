# Database Setup for Open-Source Codebase

This document provides step-by-step instructions for setting up the required PostgreSQL database tables and indexes for the open-source codebase. The codebase relies on the following tables existing with the specified structure:

- `ts_processing_node`
- `ts_arxiv`
- `ts_arxiv_embed_text`
- `ts_arxiv_embed_image`

Additionally, the `pgvector` extension is required to support the `halfvec` vector types used for embeddings.

## Prerequisites

- **PostgreSQL Database**: Ensure you have a PostgreSQL instance running.
- **`pgvector` Extension**: Required for the `halfvec` type used in embedding tables. Install it with the following SQL command:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

## Table Creation Order

The tables must be created in an order that respects foreign key dependencies:
1. `ts_processing_node` (referenced by `ts_arxiv`)
2. `ts_arxiv`
3. `ts_arxiv_embed_text` (likely references `ts_arxiv`)
4. `ts_arxiv_embed_image` (likely references `ts_arxiv`)

## 1. Create `ts_processing_node` Table

This table tracks processing nodes in the system, with a unique identifier and metadata about the node's hardware and software.

```sql
CREATE TABLE ts_processing_node (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    node_identifier varchar(255) NOT NULL UNIQUE,
    gpu_model varchar(255),
    cpu_info varchar(255),
    hostname varchar(255),
    os_info varchar(255),
    python_version varchar(100),
    first_seen_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    last_seen_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    extra_info jsonb
);
```

### Trigger for `last_seen_at`

A trigger is used to automatically update the `last_seen_at` timestamp whenever a row is updated.

#### Create Trigger Function

```sql
CREATE OR REPLACE FUNCTION update_last_seen_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.last_seen_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ language plpgsql;
```

#### Create Trigger

```sql
CREATE TRIGGER update_ts_processing_node_last_seen
BEFORE UPDATE ON ts_processing_node
FOR EACH ROW
EXECUTE FUNCTION update_last_seen_at_column();
```

## 2. Create `ts_arxiv` Table

This table stores metadata for arXiv papers, including details like authors, categories, and processing status.

```sql
CREATE TABLE ts_arxiv (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    paper_id varchar NOT NULL,
    submitter jsonb NOT NULL DEFAULT '[]'::jsonb,
    authors jsonb NOT NULL DEFAULT '[]'::jsonb,
    title varchar NOT NULL,
    comments varchar NOT NULL DEFAULT ''::varchar,
    journal_ref varchar NOT NULL DEFAULT ''::varchar,
    doi varchar NOT NULL DEFAULT ''::varchar,
    report_no varchar NOT NULL DEFAULT ''::varchar,
    categories jsonb NOT NULL DEFAULT '[]'::jsonb,
    versions jsonb NOT NULL DEFAULT '[]'::jsonb,
    hash varchar NOT NULL,
    url varchar NOT NULL,
    origin_storage_id varchar(1024) NOT NULL DEFAULT ''::varchar,
    created_at timestamp without time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone NOT NULL DEFAULT CURRENT_TIMESTAMP,
    license varchar NOT NULL DEFAULT ''::varchar,
    abstract varchar NOT NULL DEFAULT ''::varchar,
    processing_status varchar(20) DEFAULT 'pending'::varchar,
    processing_started_at timestamp without time zone,
    processing_node_id bigint REFERENCES ts_processing_node(id),
    categories_flat text[],
    priority integer NOT NULL DEFAULT 1000,
    validated boolean NOT NULL DEFAULT false,
    CONSTRAINT ts_arxiv_hash_key UNIQUE (hash)
);
```

### Notes for `ts_arxiv`

- **Foreign Key**: `processing_node_id` references `ts_processing_node(id)`.
- **Indexes**: Automatically created for the primary key (`id`) and unique constraint (`hash`).
- **Identity Column**: `id` is auto-incrementing; the sequence `ts_arxiv_id_seq` is automatically managed.

## 3. Create `ts_arxiv_embed_text` Table

This table stores text embeddings derived from arXiv papers, with references to the source paper and metadata about the embedding process.

```sql
CREATE TABLE ts_arxiv_embed_text (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id_old_chars varchar,
    title varchar,
    url varchar,
    content_type varchar NOT NULL,
    chunk_index bigint NOT NULL,
    chunk_text text NOT NULL,
    vector halfvec(768),
    model varchar NOT NULL,
    app_version varchar NOT NULL DEFAULT 'unknown',
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    original_size integer,
    hash varchar,
    source_id bigint
);

-- Add unique constraint
ALTER TABLE ts_arxiv_embed_text
ADD CONSTRAINT ts_arxiv_embed_text_unique_source_content_type_chunk
UNIQUE (source_id_old_chars, content_type, chunk_index);

-- Create index
CREATE INDEX idx_ts_arxiv_embed_text_source_id ON ts_arxiv_embed_text (source_id_old_chars);
```

### Notes for `ts_arxiv_embed_text`

- **Vector Type**: `halfvec(768)` requires the `pgvector` extension.
- **Foreign Key Suggestion**: If `source_id` references `ts_arxiv.id`, consider adding a foreign key constraint for integrity:

```sql
ALTER TABLE ts_arxiv_embed_text
ADD CONSTRAINT fk_ts_arxiv_embed_text_source_id
FOREIGN KEY (source_id) REFERENCES ts_arxiv(id);
```

## 4. Create `ts_arxiv_embed_image` Table

This table stores image embeddings derived from arXiv papers, similar to the text embeddings but with a different vector dimension.

```sql
CREATE TABLE ts_arxiv_embed_image (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id bigint,
    title varchar,
    url varchar,
    content_type varchar NOT NULL,
    chunk_index bigint NOT NULL,
    chunk_text text NOT NULL,
    vector halfvec(1152),
    model varchar NOT NULL,
    app_version varchar NOT NULL DEFAULT 'unknown',
    created_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP,
    original_size integer,
    hash varchar
);

-- Add unique constraint
ALTER TABLE ts_arxiv_embed_image
ADD CONSTRAINT ts_arxiv_embed_image_unique_source_content_type_chunk
UNIQUE (source_id, content_type, chunk_index);

-- Create indexes
CREATE INDEX idx_ts_arxiv_embed_image_source_id ON ts_arxiv_embed_image (source_id);
CREATE INDEX idx_ts_arxiv_embed_image_app_version ON ts_arxiv_embed_image (app_version);
```

### Notes for `ts_arxiv_embed_image`

- **Vector Type**: `halfvec(1152)` requires the `pgvector` extension.
- **Foreign Key Suggestion**: If `source_id` references `ts_arxiv.id`, consider adding a foreign key constraint:

```sql
ALTER TABLE ts_arxiv_embed_image
ADD CONSTRAINT fk_ts_arxiv_embed_image_source_id
FOREIGN KEY (source_id) REFERENCES ts_arxiv(id);
```

## Additional Considerations

- **Sequences**: The sequences for identity columns (e.g., `ts_arxiv_id_seq`, `ts_arxiv_embed_text_id_seq`) are automatically created and managed by PostgreSQL.
- **Timestamps**: All timestamps are `without time zone`. If your application requires time zone support, modify the column types to `timestamp with time zone`.
- **Referential Integrity**: The embedding tables (`ts_arxiv_embed_text` and `ts_arxiv_embed_image`) have `source_id` columns that likely reference `ts_arxiv.id`. Adding foreign key constraints (as suggested) can help maintain data integrity.

This documentation ensures that your database is set up correctly for the codebase to function as expected. Be sure to execute the SQL commands in the order provided to respect dependencies.