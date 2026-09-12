-- Run only against the AWS primary after both runtime health checks report
-- CUDA, the exact checkout signature and fp16. Local query lanes stay enabled.
\set ON_ERROR_STOP on
-- Match the coordinator's batch cap: this release found that unequal-cap
-- remote failover does not split a failed batch before local execution.
ALTER SYSTEM SET ii42.runtime_accelerators = '[{"url":"http://100.89.3.48:8042","weight":2,"max_batch_size":4},{"url":"http://100.89.3.48:8043","weight":2,"max_batch_size":4}]';
SELECT pg_reload_conf();
SET statement_timeout = '20min';
CREATE INDEX policy_fl_r260908_pilot_doc_ii42_idx
    ON commons.data_policy_fl_r260908_pilot
    USING ii42 (title, description)
    WITH (sae=true, field_aware=true, consistency=eventual,
          runtime_precision=fp16, semantic_impact_precision=u8,
          semantic_alpha_mass=0.50)
    WHERE btrim(COALESCE(title,'')) <> ''
       OR btrim(COALESCE(description,'')) <> '';
CREATE INDEX policy_fl_r260908_pilot_chunk_ii42_idx
    ON commons.data_policy_fl_chunks_r260908_pilot
    USING ii42 (content) INCLUDE (doc_id)
    WITH (sae=true, consistency=eventual, runtime_precision=fp16,
          semantic_impact_precision=u8, semantic_alpha_mass=0.50)
    WHERE btrim(COALESCE(content,'')) <> '';
