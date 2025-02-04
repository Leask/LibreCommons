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
CREATE UNIQUE INDEX IF NOT EXISTS ii_alpha_url_index ON ii_alpha (url);
CREATE INDEX IF NOT EXISTS ii_alpha_origin_width_index ON ii_alpha (origin_width);
CREATE INDEX IF NOT EXISTS ii_alpha_origin_height_index ON ii_alpha (origin_height);
CREATE INDEX IF NOT EXISTS ii_alpha_origin_storage_id_index ON ii_alpha (origin_storage_id);
CREATE INDEX IF NOT EXISTS ii_alpha_processed_storage_id_index ON ii_alpha (processed_storage_id);
CREATE INDEX IF NOT EXISTS ii_alpha_processed_width_index ON ii_alpha (processed_width);
CREATE INDEX IF NOT EXISTS ii_alpha_processed_height_index ON ii_alpha (processed_height);
CREATE INDEX IF NOT EXISTS ii_alpha_aspect_ratio_index ON ii_alpha (aspect_ratio);
CREATE INDEX IF NOT EXISTS ii_alpha_exif_index ON ii_alpha USING gin(exif);
CREATE INDEX IF NOT EXISTS ii_alpha_meta_index ON ii_alpha USING gin(meta);
CREATE INDEX IF NOT EXISTS ii_alpha_source_index ON ii_alpha USING gin(source);
CREATE INDEX IF NOT EXISTS ii_alpha_created_at_index ON ii_alpha (created_at);
CREATE INDEX IF NOT EXISTS ii_alpha_updated_at_index ON ii_alpha (updated_at);
CREATE INDEX IF NOT EXISTS ii_alpha_vector_index ON ii_alpha USING hnsw(vector vector_cosine_ops);
