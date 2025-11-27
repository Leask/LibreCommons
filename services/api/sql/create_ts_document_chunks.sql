CREATE TABLE ts_document_chunks (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id TEXT NOT NULL,
    chunk_id INTEGER NOT NULL,
    content TEXT,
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

CREATE INDEX idx_ts_document_chunks_bm25
ON ts_document_chunks
USING bm25 (id, document_id, chunk_id, content)
WITH (key_field='id');
