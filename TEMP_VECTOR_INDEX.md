# Temporary Vector/BM25 Index Notes

Context: `commons.chunk` and `commons.embedding` were merged into
`commons.data_policy_ca_chunks`.

At migration time there were no external vector or BM25 plugin indexes on
`commons.chunk` or `commons.embedding`.

Indexes present before the merge were ordinary btree indexes only:

- `commons.chunk_content_chars_idx`
- `commons.chunk_doc_id_ordinal_key`
- `commons.chunk_pkey`
- `commons.chunk_source_slug_idx`
- `commons.idx_chunk_doc`
- `commons.embedding_chunk_id_key`
- `commons.embedding_pkey`

No vchord/vector or psql_bm25s index was dropped during this merge.

The ordinary btree indexes/constraints were preserved on the merged table as:

- `commons.data_policy_ca_chunks__content_chars__idx`
- `commons.data_policy_ca_chunks_policy_ca_doc_id_ordinal_key`
- `commons.data_policy_ca_chunks_pkey`
- `commons.data_policy_ca_chunks__source_slug_id__idx`
- `commons.data_policy_ca_chunks__policy_ca_doc_id__idx`

`commons.data_policy_ca_chunks_embedding_id_key` was created during the merge to
verify preservation of the former `commons.embedding.id` values. It was removed
after `embedding_id` was confirmed to have no remaining references.

If BM25 is rebuilt for this table, the API currently expects:

- `commons.data_policy_ca_chunks__content__bm25_idx`

## PubMed ID Type Conversion

During conversion of `commons.data_pubmed.pmcid` / `pmid` and
`commons.data_pubmed_citation` ID columns from `text` to `bigint`, the direct
`ALTER TABLE` path was canceled because rebuilding the PubMed search indexes as
part of the heap rewrite was too slow.

The following non-structural search indexes were dropped before retrying the
type conversion. They have since been rebuilt with the new index naming scheme:

```sql
CREATE INDEX data_pubmed__title__bm25_idx
ON commons.data_pubmed
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE (btrim(COALESCE(title, ''::text)) <> ''::text);
```

```sql
CREATE INDEX data_pubmed_vector_index
ON commons.data_pubmed
USING vchordrq (vector halfvec_l2_ops)
WITH (options='
    residual_quantization = true
    [build.internal]
    lists = [10000]
    build_threads = 4
    spherical_centroids = false
');
```

## Commons BM Search BM25 Cleanup

The following `psql_bm25s` indexes were dropped from `commons.data_arxiv` while
cleaning up BM search indexes in `commons`:

```sql
CREATE INDEX data_arxiv__title__bm25_idx
ON commons.data_arxiv
USING psql_bm25s (title)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE (btrim(COALESCE(title, ''::text)) <> ''::text);
```

```sql
CREATE INDEX data_arxiv__abstract__bm25_idx
ON commons.data_arxiv
USING psql_bm25s (abstract)
WITH (
    consistency = 'eventual',
    text_lowercase = true,
    text_stem_english = false,
    text_fold_diacritics = true
)
WHERE (btrim(COALESCE(abstract, ''::text)) <> ''::text);
```
