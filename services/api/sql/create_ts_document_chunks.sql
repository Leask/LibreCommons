CREATE TABLE ts_document_chunks (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id TEXT NOT NULL,
    chunk_id INTEGER NOT NULL,
    content TEXT,
    vector halfvec(768),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_ts_document_chunks_document_id
ON ts_document_chunks (document_id);

CREATE INDEX idx_ts_document_chunks_chunk_id
ON ts_document_chunks (chunk_id);

CREATE UNIQUE INDEX idx_ts_document_chunks_unique_chunk
ON ts_document_chunks (document_id, chunk_id);

CREATE INDEX idx_ts_document_chunks_updated_at
ON ts_document_chunks (updated_at);

CREATE INDEX idx_ts_document_chunks_vector
ON ts_document_chunks
USING vchordrq (vector halfvec_l2_ops)
WITH (options='
    residual_quantization = true
    [build.internal]
    lists = [6500]
    build_threads = 4
    spherical_centroids = false
');
