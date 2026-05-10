# VectorChord RaBitQ8 Probes Benchmark

Date: 2026-04-24

Database: elm `ii_dev`

## Purpose

Tune per-index `vchordrq.probes` values after migrating Commons vector storage
to `rabitq8(256)`. The previous value, `100`, was only a temporary safety
default and was not selected from corpus-specific recall measurements.

## Method

The benchmark used real vectors sampled from each indexed Commons table.

- Query expression: `ORDER BY vector <-> quantize_to_rabitq8(...::vector)`
- Ground truth: `vchordrq_evaluate_query_recall(..., accu_probes => '65535')`
- `vchordrq.epsilon`: `1.9`
- Main-table target: `LIMIT 300`, matching the current vector candidate count
  for arXiv, PubMed, and policy chunk hybrid retrieval.
- Final-result sensitivity check: `LIMIT 30`, matching the default returned
  result scale.
- Reported latency is warm-cache SQL execution time for the ANN query only,
  measured from the client.

VectorChord documentation describes `vchordrq.probes` as the number of index
lists/cells to search. Higher values improve recall by searching more clusters
but increase latency. VectorChord also provides
`vchordrq_evaluate_query_recall()` to compare current ANN results with a high
probe or exact reference result.

## Selected Values

| Index | Lists | Selected probes | Reason |
| --- | ---: | ---: | --- |
| `data_arxiv__vector__vchord_idx` | 8000 | 256 | Engineering tradeoff for hybrid retrieval: 256 preserved representative hybrid top-20 results versus 512 while lowering the cost of the vector leg. 128 changed arXiv tail ranks in the top-20 candidate set, so it is too aggressive for the current SQL path. |
| `data_pubmed__vector__vchord_idx` | 15000 | 128 | Follow-up live checks showed PubMed does not need the arXiv-specific 256-probe setting for the current hybrid path. 128 keeps the vector leg cheaper; a fixed-query-vector AWS primary spot check returned vector top-300 in about 26 ms, with the actual vchord index scan around 10.5 ms. |
| `data_policy_ca_chunks__vector__vchord_idx` | 9000 | 128 | Policy chunks already had strong `LIMIT 30` recall at 128 and lower latency than higher probe counts; hybrid retrieval should not pay the larger 256 cost by default. |
| `data_policy_wa_chunks__vector__vchord_idx` | 6000 | 128 | Washington policy chunks follow the same chunk-level retrieval policy as California: 128 is the default balance for document-internal and policy hybrid retrieval. |
| `data_policy_tx_chunks__vector__vchord_idx` | 1000 | 128 | Texas policy chunks are smaller than CA/WA; 128 remains the standard chunk-level setting and avoids per-source query GUC divergence. |
| `sys_chunks__vector__vchord_idx` | 512 | 128 | This table can grow with hot document chunks, but it is operational hot data rather than source-of-truth corpus data; 128 is a practical balance. |

`data_policy_ca_chunks_reordered_exp.vector` is also `rabitq8(256)`, but it has
no active vchordrq index, so no probes value applies.

## Round 1: Broad Sweep, LIMIT 300

12 sampled query vectors per table.

| Table | Probes | Recall avg | Recall min | Recall p10 | Latency avg ms | Latency p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| arxiv | 32 | 0.8014 | 0.6367 | 0.6367 | 11.88 | 13.74 |
| arxiv | 64 | 0.8872 | 0.7400 | 0.7700 | 17.86 | 23.08 |
| arxiv | 96 | 0.9267 | 0.7967 | 0.8300 | 20.44 | 24.79 |
| arxiv | 128 | 0.9458 | 0.8433 | 0.8700 | 24.51 | 33.30 |
| arxiv | 192 | 0.9681 | 0.9133 | 0.9167 | 27.32 | 31.16 |
| arxiv | 256 | 0.9764 | 0.9367 | 0.9433 | 32.89 | 38.21 |
| pubmed | 32 | 0.8964 | 0.6400 | 0.7133 | 15.72 | 25.05 |
| pubmed | 64 | 0.9408 | 0.7467 | 0.9100 | 22.30 | 51.91 |
| pubmed | 96 | 0.9547 | 0.7833 | 0.9267 | 32.10 | 85.38 |
| pubmed | 128 | 0.9675 | 0.8433 | 0.9400 | 34.40 | 80.86 |
| pubmed | 192 | 0.9803 | 0.9300 | 0.9567 | 40.45 | 91.97 |
| pubmed | 256 | 0.9872 | 0.9567 | 0.9667 | 47.44 | 91.94 |
| pubmed | 384 | 0.9917 | 0.9767 | 0.9767 | 56.67 | 105.22 |
| policy_ca_chunks | 32 | 0.9522 | 0.7100 | 0.8667 | 11.72 | 14.72 |
| policy_ca_chunks | 64 | 0.9781 | 0.8767 | 0.9100 | 16.12 | 18.31 |
| policy_ca_chunks | 96 | 0.9864 | 0.9300 | 0.9433 | 19.61 | 30.63 |
| policy_ca_chunks | 128 | 0.9911 | 0.9367 | 0.9733 | 21.91 | 25.06 |
| policy_ca_chunks | 192 | 0.9944 | 0.9500 | 0.9900 | 27.39 | 38.72 |
| policy_ca_chunks | 256 | 0.9964 | 0.9733 | 0.9900 | 33.06 | 46.46 |
| policy_ca_chunks | 384 | 0.9978 | 0.9833 | 0.9933 | 42.87 | 48.30 |

## Round 2: Harder Sample, LIMIT 300

20 sampled query vectors per table.

| Table | Probes | Recall avg | Recall min | Recall p10 | Latency avg ms | Latency p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| arxiv | 192 | 0.9243 | 0.7133 | 0.8267 | 29.77 | 37.20 |
| arxiv | 256 | 0.9467 | 0.7567 | 0.8667 | 38.34 | 46.29 |
| arxiv | 384 | 0.9670 | 0.8133 | 0.9067 | 43.86 | 59.44 |
| arxiv | 512 | 0.9782 | 0.8467 | 0.9467 | 60.16 | 109.49 |
| arxiv | 768 | 0.9887 | 0.9233 | 0.9767 | 65.95 | 94.65 |
| arxiv | 1024 | 0.9935 | 0.9500 | 0.9867 | 81.51 | 104.46 |
| pubmed | 192 | 0.9482 | 0.7267 | 0.8900 | 30.38 | 44.02 |
| pubmed | 256 | 0.9582 | 0.7767 | 0.9100 | 37.21 | 52.37 |
| pubmed | 384 | 0.9713 | 0.8267 | 0.9333 | 44.58 | 60.51 |
| pubmed | 512 | 0.9782 | 0.8567 | 0.9400 | 56.74 | 80.07 |
| pubmed | 768 | 0.9878 | 0.9333 | 0.9667 | 67.61 | 105.63 |
| pubmed | 1024 | 0.9928 | 0.9567 | 0.9733 | 83.61 | 115.12 |
| policy_ca_chunks | 128 | 0.9798 | 0.8167 | 0.9667 | 24.27 | 39.76 |
| policy_ca_chunks | 192 | 0.9880 | 0.8800 | 0.9733 | 30.58 | 57.67 |
| policy_ca_chunks | 256 | 0.9910 | 0.9033 | 0.9767 | 34.38 | 52.31 |

## Final-Result Sensitivity, LIMIT 30

20 sampled query vectors per table.

| Table | Probes | Recall avg | Recall min | Recall p10 | Latency avg ms | Latency p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| arxiv | 384 | 0.9867 | 0.8667 | 0.9667 | 25.77 | 39.18 |
| arxiv | 512 | 0.9917 | 0.8667 | 1.0000 | 30.94 | 40.65 |
| arxiv | 768 | 0.9967 | 0.9333 | 1.0000 | 40.63 | 49.97 |
| arxiv | 1024 | 1.0000 | 1.0000 | 1.0000 | 51.54 | 62.38 |
| pubmed | 384 | 0.9817 | 0.8667 | 0.9333 | 29.86 | 43.64 |
| pubmed | 512 | 0.9867 | 0.8667 | 0.9667 | 34.47 | 40.39 |
| pubmed | 768 | 0.9900 | 0.9000 | 0.9667 | 49.19 | 58.05 |
| pubmed | 1024 | 0.9933 | 0.9000 | 1.0000 | 60.32 | 68.53 |
| policy_ca_chunks | 128 | 0.9933 | 0.9333 | 0.9667 | 14.27 | 18.51 |
| policy_ca_chunks | 192 | 0.9983 | 0.9667 | 1.0000 | 17.66 | 21.47 |
| policy_ca_chunks | 256 | 1.0000 | 1.0000 | 1.0000 | 22.14 | 30.82 |

## Sys Chunks

`commons.sys_chunks` had 6 rows at test time. All tested values had perfect
recall. Because this table can grow with hot document chunks, the final applied
value is `128` rather than the smallest passing value.

| Probes | Recall avg | Recall min | Latency avg ms | Latency p95 ms |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1.0000 | 1.0000 | 0.60 | 0.75 |
| 4 | 1.0000 | 1.0000 | 0.69 | 0.92 |
| 8 | 1.0000 | 1.0000 | 0.67 | 0.94 |
| 16 | 1.0000 | 1.0000 | 0.54 | 0.60 |
| 32 | 1.0000 | 1.0000 | 0.61 | 0.77 |
| 64 | 1.0000 | 1.0000 | 0.59 | 0.73 |

## Applied Database Settings

The following metadata-only changes were applied to both elm and production:

```sql
ALTER INDEX commons.data_arxiv__vector__vchord_idx SET (probes = '256');
ALTER INDEX commons.data_pubmed__vector__vchord_idx SET (probes = '128');
ALTER INDEX commons.data_policy_ca_chunks__vector__vchord_idx
    SET (probes = '128');
ALTER INDEX commons.data_policy_wa_chunks__vector__vchord_idx
    SET (probes = '128');
ALTER INDEX commons.data_policy_tx_chunks__vector__vchord_idx
    SET (probes = '128');
ALTER INDEX commons.sys_chunks__vector__vchord_idx SET (probes = '128');
```

## Engineering Speed Check

After the final engineering probes were selected, vector-only `LIMIT 300`
latency was spot-checked on the AWS primary without explicitly setting
`vchordrq.probes`.

| Server | arXiv ms | PubMed ms |
| --- | ---: | ---: |
| AWS primary | 26.11 | 26.39 |

The current settings are chosen against the database-side hybrid query, not as
pure vector-only recall targets. Only arXiv remains at 256 probes because 128
changed representative hybrid top-20 tail ranks. PubMed and chunk-level vector
indexes use 128 probes on both AWS and elm.
