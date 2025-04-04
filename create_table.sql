CREATE TABLE ms_marco (
    id BIGSERIAL PRIMARY KEY,
    item_id BIGINT,
    answers TEXT[],  -- Array of answers
    query TEXT,
    passage_text TEXT,
    is_selected INTEGER,
    url TEXT,
    query_id TEXT,
    query_type TEXT,
    well_formed_answers TEXT[],  -- Array of well formed answers
    vector VECTOR(3584)
);

ALTER TABLE ms_marco ADD COLUMN passage_id BIGINT;

CREATE INDEX IF NOT EXISTS ms_marco_passage_text ON ms_marco
USING bm25 (id, passage_text) WITH (key_field='id');
