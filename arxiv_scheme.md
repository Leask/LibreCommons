# arXiv Main Table Schema Notes

This document records the current `public.arxiv` main-table fields after the
schema cleanup work. It focuses on whether each field is maintained by the
current hamster pipeline and whether the API/retrieval layer uses it.

Current hamster arXiv flow:

```text
ArxivOAIHarvester -> PreprocessWorker -> hamster.postprocess.get_document_ready
```

- `ArxivOAIHarvester` inserts new arXiv OAI metadata.
- `ArxivOAIHarvester` uses `metadataPrefix=arXiv` as the canonical source and
  supplements each harvest date with `metadataPrefix=arXivRaw` for `submitter`
  and the current maximum version.
- `PreprocessWorker` and postprocess fill extracted text, vector, and stage.
- Existing arXiv rows are skipped for full metadata insert, but the harvester
  refreshes the `submitter` and `version` supplement from `arXivRaw`.

Statistics were measured on `public.arxiv` with `2,829,093` rows.

| Field | Type | Fill | Hamster maintenance | API/retrieval use | Notes |
|---|---:|---:|---|---|---|
| `id` | `citext` | 100.00% | OAI writes it; preprocess uses it as primary key. | Query, metadata, sitemap, document URLs. | Native case-insensitive arXiv id primary key. |
| `submitter` | `text` | 99.46% | OAI writes it from `arXivRaw`. | Returned as `extended.submitter`. | A single submitter string; empty string when unavailable. |
| `authors` | `text[]` | 100.00% | OAI writes it. | Metadata and result display. | Healthy. |
| `title` | `text` | 100.00% | OAI writes it; postprocess uses it for vector text. | BM25, metadata, rerank, display. | Healthy. |
| `comments` | `text` | 73.07% | OAI writes it. | Returned as `extended.comments`. | Sparse by nature. |
| `journal_ref` | `text` | 30.00% | OAI writes it. | Returned as `journal`. | Sparse by nature. |
| `doi` | `text` | 41.94% | OAI writes it. | Returned as `doi`. | Sparse by nature. |
| `report_no` | `text` | 6.57% | OAI writes it. | Returned as `extended.report_no`. | Official arXiv report number; sparse by nature. |
| `categories` | `text[]` | 100.00% | OAI writes it. | Category filter and metadata display. | Healthy. |
| `version` | `smallint` | 100.00% | OAI writes max version from `arXivRaw` version history. | API formats it as `extended.versions`; PDF/GCS fallback expands it to `v1..vN`. | Healthy. DB stores only the maximum numeric version. |
| `origin_storage_id` | `text` | 99.89% | `ArxivPDFFetcher` helper reads/writes it, but that helper is not in the current main hamster pipeline. | Not used by retrieval/API metadata. | Legacy fetch state unless PDF fetcher is restored. |
| `updated_at` | `timestamptz` | 100.00% | DB trigger refreshes it on every local row update, including stage, text, vector, and supplement updates. | Sitemap `lastmod`. | Represents local row update time, not source metadata update time. |
| `license` | `text` | 46.84% | OAI writes it. | Metadata display. | Sparse by nature. |
| `abstract` | `text` | 100.00% | OAI writes it; postprocess uses it for vector text. | BM25, metadata, rerank, display. | Healthy. |
| `citation_count` | `integer` | 83.50% | Current hamster does not write or update it. | Search ranking and metadata `reference_count`. | Used but stale unless a citation updater exists. |
| `ads_bibcode` | `text` | 83.20% | Current hamster does not write or update it. | Not used by current API/retrieval paths. | High-fill legacy ADS enrichment id. |
| `publish_date` | `integer` | 100.00% | OAI insert infers it from arXiv id. | Date filter, scoring, cutoff, metadata. | Stores `YYYYMM`; metadata is now explicitly `NOT NULL`. |
| `orgs_ror` | `text[]` | 40.46% | Current hamster does not write or update it. | Metadata organization-name lookup. | Used but depends on old enrichment. |
| `orgs_nk` | `text[]` | 26.70% | Current hamster does not write or update it. | Metadata organization-name lookup. | Used but depends on old enrichment. |
| `organizations` | `text` | 41.85% | Current hamster does not write or update it. | Organization filter via `ILIKE`. | Used but depends on old enrichment. |
| `introduction` | `text` | 71.33% | Postprocess extracts it from markdown and writes it. | Introduction BM25, metadata, vector text. | Healthy if markdown extraction works. |
| `stage` | `integer` | 100.00% | OAI sets `0`; postprocess transitions it to `1`/`2`. | Search and sitemap filters. | Healthy. |
| `vector` | `halfvec` | 95.52% | Postprocess builds it from `[title, abstract, introduction]`. | Vector search. | Healthy for processed rows. |

## Field Status Summary

Healthy and actively maintained:

- `id`
- `submitter`
- `authors`
- `title`
- `comments`
- `journal_ref`
- `doi`
- `report_no`
- `categories`
- `version`
- `license`
- `abstract`
- `publish_date`
- `introduction`
- `stage`
- `vector`

Used but not currently maintained by the main hamster pipeline:

- `citation_count`
- `orgs_ror`
- `orgs_nk`
- `organizations`

Current code references exist, but maintenance path is outside the main hamster
pipeline:

- `origin_storage_id`

Legacy or potentially stale field:

- `ads_bibcode`

The most important live-risk fields are `citation_count`, `orgs_ror`,
`orgs_nk`, and `organizations`: retrieval and metadata behavior use them, but
the current hamster path cannot regenerate them for new or changed records.

## Version Storage Note

`version` is stored as one `smallint` containing the maximum known arXiv
version number. The API boundary expands `version = 3` to
`extended.versions = ['v1', 'v2', 'v3']` for compatibility with PDF/GCS fallback
and existing response shape.

This keeps the large table compact while preserving the only version behavior
the current code needs: trying the latest available PDF version first and
returning a familiar version list in metadata.
