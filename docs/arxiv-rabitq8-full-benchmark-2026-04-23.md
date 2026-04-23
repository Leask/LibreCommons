# arXiv RaBitQ8 Full Benchmark (2026-04-23)

This report records a full-dataset benchmark for mirroring arXiv vectors from
the existing `halfvec(256)` representation into `rabitq8(256)` and comparing
storage, latency, and recall against the production arXiv vector index.

## Environment

- PostgreSQL extension: `vchord 1.1.1`
- Existing arXiv vector column: `commons.data_arxiv.vector halfvec(256)`
- Existing production index:
  - access method: `vchordrq`
  - operator class: `halfvec_l2_ops`
  - options:
    - `residual_quantization = true`
    - `lists = [8000]`
    - `build_threads = 4`
    - `spherical_centroids = false`
- Query-time settings:
  - `vchordrq.probes = 100`
  - `vchordrq.epsilon = 1.9`

## Notes About RaBitQ8

VectorChord 1.1 adds native `rabitq8` and `rabitq4` types. For `rabitq8`,
indexing uses `rabitq8_l2_ops` for L2 search.

`residual_quantization = true` is not supported for `rabitq8`, so the test
index used the same `lists`, `build_threads`, and `spherical_centroids`
settings as the production arXiv index, but omitted residual quantization.

## Dataset

- Full arXiv vectors with non-null `vector`: `2,702,208`

The test mirror table was created as:

```sql
CREATE TABLE commons.tmp_arxiv_rq8_full_bench (
    id text,
    embedding rabitq8(256)
);

INSERT INTO commons.tmp_arxiv_rq8_full_bench (id, embedding)
SELECT id::text, quantize_to_rabitq8(vector)
FROM commons.data_arxiv
WHERE vector IS NOT NULL;
```

The test index was created as:

```sql
CREATE INDEX tmp_arxiv_rq8_full_bench_vchord_idx
ON commons.tmp_arxiv_rq8_full_bench USING vchordrq
(embedding rabitq8_l2_ops)
WITH (options = $$
    [build.internal]
    lists = [8000]
    build_threads = 4
    spherical_centroids = false
$$);
```

The mirror table was dropped after the benchmark to free space.

## Build Cost

- Full `rabitq8` mirror insert: `48.31s`
- Full `rabitq8` index build: `891.0s`
- Total setup time: `940.13s`

## Storage

Measured sizes:

- Production arXiv vector index: `3159 MB`
- Full `rabitq8` mirror table: `847 MB`
- Full `rabitq8` mirror index: `1222 MB`
- Full `rabitq8` mirror total: `2069 MB`

Per-vector storage estimate from sampled rows:

- `halfvec(256)`: `519.95 bytes`
- `rabitq8(256)`: `280.00 bytes`

This means:

- vector payload dropped by about `46%`
- test total footprint (`rq8 table + rq8 index`) stayed well below the current
  production arXiv vector index alone

## Benchmark Method

- Query count: `20`
- Ground truth: full-table exact search on `commons.data_arxiv` with index
  scans disabled
- Approximate baseline: current production arXiv `halfvec` vchordrq index
- Approximate candidate: full `rabitq8` mirror vchordrq index
- Metric:
  - `recall@10`
  - `recall@50`
  - latency

## Results

Exact full scan:

- avg latency: `2997.06 ms`
- p50 latency: `2999.91 ms`
- p95 latency: `3067.04 ms`

Production `halfvec` index:

- avg latency: `90.33 ms`
- p50 latency: `78.41 ms`
- p95 latency: `131.12 ms`
- avg `recall@10`: `0.975`
- min `recall@10`: `0.8`
- avg `recall@50`: `0.955`
- min `recall@50`: `0.82`

Full `rabitq8` mirror:

- avg latency: `20.89 ms`
- p50 latency: `17.80 ms`
- p95 latency: `35.88 ms`
- avg `recall@10`: `0.955`
- min `recall@10`: `0.8`
- avg `recall@50`: `0.949`
- min `recall@50`: `0.76`

## Interpretation

Compared with the current production arXiv vector path:

- `rabitq8` was about `4.3x` faster on average
- `rabitq8` recall was slightly lower, but still close:
  - `recall@10`: `0.955` vs `0.975`
  - `recall@50`: `0.949` vs `0.955`
- storage dropped materially:
  - vector payload around `46%` smaller by sampled row size
  - full mirror table + index `2069 MB`
  - current production vector index alone `3159 MB`

The production `halfvec` index still had the best recall. However, the gap was
small relative to the latency and storage gains from `rabitq8`.

## Recommendation

`rabitq8` is a credible replacement candidate for arXiv ANN storage if the
service can accept a small recall drop in exchange for:

- materially lower storage
- materially lower buffer-cache pressure
- materially lower query latency

The safest next step is not an immediate in-place swap. Instead:

1. add a persistent `rabitq8(256)` mirror column on arXiv
2. build a shadow `vchordrq` index with `rabitq8_l2_ops`
3. benchmark real retrieval traffic or replay queries
4. if needed, add a rerank stage using the original `halfvec` column on the
   top ANN candidates
