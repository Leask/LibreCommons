-- MATERIALIZED VIEW / Done:

CREATE MATERIALIZED VIEW sc_cc12m AS SELECT id, url, caption, caption_long, origin_width, origin_height, origin_storage_id, processed_storage_id, processed_width, processed_height, aspect_ratio, exif, meta, vector, created_at, updated_at FROM ds_cc12m WHERE processed_storage_id != '' AND similar_to = 0 AND aspect_ratio >= 0.5 AND aspect_ratio <= 2.0;

doing:
- reembedding images with new embedding model:  ./run_embedding_worker.py
- python wiki_load.py
- python run_embedding_text_worker.py
- python run_datasetfetch_host.py @ 735850
