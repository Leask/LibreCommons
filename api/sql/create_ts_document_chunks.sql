CREATE SCHEMA IF NOT EXISTS commons;

CREATE TABLE commons.sys_chunks (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id TEXT NOT NULL,
    chunk_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    vector halfvec(256) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE OR REPLACE FUNCTION commons.touch_sys_chunks_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trig_touch_sys_chunks ON commons.sys_chunks;

CREATE TRIGGER trig_touch_sys_chunks
BEFORE UPDATE ON commons.sys_chunks
FOR EACH ROW
EXECUTE FUNCTION commons.touch_sys_chunks_updated_at();

CREATE INDEX sys_chunks__document_id__idx
ON commons.sys_chunks (document_id);

CREATE INDEX sys_chunks__chunk_id__idx
ON commons.sys_chunks (chunk_id);

CREATE UNIQUE INDEX sys_chunks__document_id_chunk_id__uidx
ON commons.sys_chunks (document_id, chunk_id);

CREATE INDEX sys_chunks__updated_at__idx
ON commons.sys_chunks (updated_at);

CREATE INDEX sys_chunks__vector__vchord_idx
ON commons.sys_chunks
USING vchordrq (vector halfvec_l2_ops)
WITH (options='
    residual_quantization = true
    [build.internal]
    lists = [6500]
    build_threads = 4
    spherical_centroids = false
');
