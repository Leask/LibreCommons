-- MATERIALIZED VIEW / Done:

CREATE MATERIALIZED VIEW sc_cc12m AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_cc12m WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

CREATE MATERIALIZED VIEW sc_cc12m_woman AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_cc12m_woman WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

CREATE MATERIALIZED VIEW sc_vintage_450k AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_vintage_450k WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

CREATE MATERIALIZED VIEW sc_wikipedia_featured AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_wikipedia_featured WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

CREATE MATERIALIZED VIEW sc_cc12m_cleaned AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_cc12m_cleaned WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

-- MATERIALIZED VIEW / Pending:

CREATE MATERIALIZED VIEW sc_megalith_10m AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_megalith_10m WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

CREATE MATERIALIZED VIEW sc_pd12m AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_pd12m WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

-- MATERIALIZED VIEW / Planning:

-- NEED Scripts for updating the materialized views

-- Deduplicated Datasets:

CREATE TABLE IF NOT EXISTS ii_alpha (
    id BIGSERIAL PRIMARY KEY,
    url VARCHAR NOT NULL,
    caption VARCHAR NOT NULL DEFAULT '',
    caption_long VARCHAR NOT NULL DEFAULT '',
    origin_width BIGINT NOT NULL DEFAULT 0,
    origin_height BIGINT NOT NULL DEFAULT 0,
    origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
    processed_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
    processed_width BIGINT NOT NULL DEFAULT 0,
    processed_height BIGINT NOT NULL DEFAULT 0,
    aspect_ratio DOUBLE PRECISION NOT NULL DEFAULT 0,
    exif JSONB NOT NULL DEFAULT '{}',
    meta JSONB NOT NULL DEFAULT '{}',
    source JSONB NOT NULL DEFAULT '[]';
    vector VECTOR(768) DEFAULT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)

INSERT INTO ii_alpha SELECT * FROM sc_cc12m;

ALTER TABLE ii_alpha ADD COLUMN caption_qw25vl VARCHAR NOT NULL DEFAULT '';
ALTER TABLE ii_alpha ADD COLUMN caption_long_qw25vl VARCHAR NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS ii_alpha_caption_qw25vl_index ON ii_alpha (caption_qw25vl) WHERE caption_qw25vl = '';
CREATE INDEX IF NOT EXISTS ii_alpha_caption_long_qw25vl_index ON ii_alpha (caption_long_qw25vl) WHERE caption_long_qw25vl = '';

-- Working on siglip:

ALTER TABLE ii_alpha ADD COLUMN vector_siglip VECTOR(1152) DEFAULT NULL;
CREATE INDEX IF NOT EXISTS ii_alpha_vector_siglip_null_index ON ii_alpha (vector_siglip) WHERE vector_siglip IS NULL;
CREATE INDEX IF NOT EXISTS ii_alpha_vector_siglip_index ON ii_alpha USING hnsw(vector_siglip vector_cosine_ops);

-- Working on Wikipedia dataset:

CREATE TABLE IF NOT EXISTS ts_wikipedia_en (
    id BIGSERIAL PRIMARY KEY,
    title VARCHAR NOT NULL DEFAULT '',
    url VARCHAR NOT NULL,
    redirect VARCHAR NOT NULL DEFAULT '',
    redirecturl VARCHAR NOT NULL DEFAULT '',
    contributor_username VARCHAR DEFAULT NULL,
    contributor_id BIGINT DEFAULT NULL,
    revisionid BIGINT DEFAULT NULL,
    parentid BIGINT DEFAULT NULL,
    origin BIGINT DEFAULT NULL,
    namespace VARCHAR NOT NULL DEFAULT '',
    timestamp TIMESTAMP DEFAULT NULL,
    comment VARCHAR NOT NULL DEFAULT '',
    model VARCHAR DEFAULT NULL,
    format VARCHAR DEFAULT NULL,
    sha1 VARCHAR DEFAULT NULL,
    origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);


CREATE TABLE IF NOT EXISTS ts_text_0000001_en (
    id BIGSERIAL PRIMARY KEY,
    title VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    snapshot VARCHAR NOT NULL,
    chunk_index BIGINT NOT NULL,
    chunk_text VARCHAR NOT NULL,
    source_db VARCHAR NOT NULL,
    source_id BIGINT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE ts_text_0000001_en ADD COLUMN vector VECTOR(1536) DEFAULT NULL;
CREATE INDEX IF NOT EXISTS ts_text_0000001_en_source_db_index ON ts_text_0000001_en (source_db);
CREATE INDEX IF NOT EXISTS ts_text_0000001_en_source_id_index ON ts_text_0000001_en (source_id);
CREATE INDEX IF NOT EXISTS ts_text_0000001_en_chunk_index_index ON ts_text_0000001_en (chunk_index);
CREATE UNIQUE INDEX IF NOT EXISTS ts_text_0000001_en_source_index ON ts_text_0000001_en (source_db, source_id, chunk_index);
CREATE INDEX IF NOT EXISTS ts_text_0000001_en_vector_index ON ts_text_0000001_en USING hnsw(vector vector_cosine_ops);

CREATE TABLE IF NOT EXISTS ts_arxiv (
    id BIGSERIAL PRIMARY KEY,
    paper_id VARCHAR NOT NULL, -- id
    submitter JSONB NOT NULL DEFAULT '[]',
    authors JSONB NOT NULL DEFAULT '[]',
    title VARCHAR NOT NULL,
    comments VARCHAR NOT NULL DEFAULT '',
    journal_ref VARCHAR NOT NULL DEFAULT '', -- journal-ref
    doi VARCHAR NOT NULL DEFAULT '',
    report_no VARCHAR NOT NULL DEFAULT '', -- report-no
    categories JSONB NOT NULL DEFAULT '[]',
    versions JSONB NOT NULL DEFAULT '[]',
    hash VARCHAR NOT NULL, --abstract_md5
    url VARCHAR NOT NULL,
    origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
ALTER TABLE ts_arxiv ADD COLUMN license VARCHAR NOT NULL DEFAULT '';
ALTER TABLE ts_arxiv ADD COLUMN abstract VARCHAR NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS ts_arxiv_url_index ON ts_arxiv (url);


SELECT * FROM pg_available_extensions;
CREATE EXTENSION pg_search;
CREATE INDEX IF NOT EXISTS ts_text_0000001_en_chunk_text ON ts_text_0000001_en
USING bm25 (id, title, url, chunk_text) WITH (key_field='id');


-- Working on Wikipedia dataset:
-- wikiextractor enwiki-20250201-pages-articles-multistream.xml --json -o wiki_ext --no-templates
CREATE TABLE IF NOT EXISTS ts_wikipedia_en_2 (
    id BIGSERIAL PRIMARY KEY,
    revid BIGINT NOT NULL,
    url VARCHAR NOT NULL,
    title VARCHAR NOT NULL DEFAULT '',
    origin_storage_id VARCHAR(1024) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)


doing:
- reembedding images with new embedding model:  ./run_embedding_worker.py
- python wiki_load.py
- python run_embedding_text_worker.py
- python run_datasetfetch_host.py @ 735850
