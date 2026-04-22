# policy_ca Hybrid Retrieval: Current Baseline and Next Phase

Date: 2026-04-21

## Purpose

This note records the currently validated `policy_ca` retrieval design
before the next phase of work begins.

The goal is to preserve the known-good query shape, the measured
tradeoffs, and the next-step direction so the implementation can move
forward without losing the current baseline.

## Current Validated Baseline

The current `policy_ca` direction is:

1. vector recall starts from `commons.data_policy_ca_chunks`
2. chunk hits are aggregated into document candidates
3. lexical BM25 comes from the main document table
   `commons.data_policy_ca`
4. the later stages of fusion, filtering, ranking, and top-k selection
   run at document level
5. the result list remains document-oriented, with one best chunk kept
   for snippet/preview

This is the key difference from the earlier Python-side merge path,
which merged chunk-level BM25 and chunk-level vector results directly and
only deduplicated documents at the end.

## Why This Baseline Was Chosen

This shape is currently the most defensible compromise for `policy_ca`:

- vector recall still uses chunk content, which is where the strongest
  semantic signal lives
- BM25 uses `title + description` on the main table, which is more
  consistent with `arxiv` and `pubmed`
- the later scoring stages operate on document candidates rather than
  raw chunk rows

That makes the back half of the query more consistent with the other
corpora, even though the first-stage vector retrieval still begins from
chunks.

## Current Score Strategy

The working hybrid score shape is:

- `vector_sim = max(0, 1 - l2^2 / 2)`
- `vector_conf` is gated by the current confidence window
- `bm25_norm = bm25_score / max_bm25_score_in_pool`
- `hybrid_score = vector_conf * sqrt(vector_sim) + 0.6 * bm25_norm`

Important points:

- no lexical fallback is part of the mainline design
- if main-table BM25 contributes zero after filters, the query naturally
  becomes vector-dominant
- `matched_chunks` is useful metadata but is not yet part of the score

## Current Candidate Aggregation Rule

The current direction for the vector side is:

- retrieve top-N chunk candidates from the chunk vector index
- aggregate them to document candidates
- keep:
  - `doc_id`
  - best chunk id
  - best chunk content
  - `MIN(distance)` as document vector distance
  - `matched_chunks`

The current baseline interpretation is:

- document vector score comes from the best chunk
- aggregation should not yet reward multiple matching chunks directly
- `matched_chunks` is retained for later evaluation, not scoring

## Measured Findings That Matter

### 1. Main-table BM25 candidate budget

For the current policy workload, BM25 candidate budget around `100`
looked like the right first default:

- `50` was too small and lost lexical winners too easily
- `100` recovered the expected lexical support
- `200` was only a modest improvement over `100`

### 2. Hard-filter multilingual voter-guide cases

For `ca_sos_vig`-style cases:

- vector remained the dominant useful signal
- main-table BM25 often contributed zero after filtering
- automatic chunk lexical fallback was noisier and should not be part of
  the default path

### 3. Explicit doc-candidate grouping

The newer grouped-candidate prototype performed about as well as the
earlier doc-level prototype while being semantically cleaner:

- vector recall still begins from chunks
- the query explicitly groups chunk hits to document candidates
- later phases run at document level

This is the current preferred baseline.

## What Is Not Part of the Current Baseline

The following ideas are explicitly not part of the current default path:

- automatic chunk lexical fallback
- score bonuses from `matched_chunks`
- a claim that `policy_ca` now behaves exactly like `arxiv` or `pubmed`

The current baseline is better aligned with those corpora, but it still
starts from chunk-level vector retrieval.

## Next Phase

The next phase is to push the chunk-to-document aggregation lower in the
stack by introducing a doc-aware vector candidate helper.

Target behavior:

- lower layer collects chunk vector hits
- lower layer deduplicates and aggregates by `doc_id`
- upper retrieval stages receive document candidates

The intended result is:

- less policy-specific query complexity in the upper path
- a more natural candidate interface for later fusion
- later stages that are closer to the `arxiv` / `pubmed` document-level
  retrieval shape

This note is the freeze point for the current validated baseline.

## Adaptive Expansion Refinement

The current SQL-stage refinement is to treat chunk-vector retrieval as a
budgeted candidate collector with staged expansion.

The important result from live evaluation is:

- `vector_k = 200` is a good first pass
- `vector_k = 400` is the right second pass for uncertain queries
- `vector_k = 800` is not the default path and should be treated as a
  later high-recall option, not a normal first-line budget

### Why staged expansion is needed

The grouped doc-candidate path behaves differently across query families:

- some general policy queries already look stable at `200`
- some lexical-heavy policy queries improve materially at `400`
- hard-filter multilingual voter-guide queries are already stable at
  `200` and do not benefit from further expansion in the top results

This means a fixed vector budget is too rigid.

### Practical staged rule

Current recommended SQL-stage rule:

1. start with `vector_k = 200`
2. collect doc-aware vector candidates
3. collect main-table BM25 candidates
4. inspect:
   - filtered vector-doc candidate count
   - whether BM25 has any filtered candidates at all
   - how many top BM25 documents are already covered by the current
     vector doc-candidate set

Recommended default decision:

- if filtered BM25 contributes zero documents:
  - remain vector-dominant
  - do not force lexical fallback
  - only expand if the filtered vector doc-candidate set is genuinely
    sparse
- if filtered BM25 is present:
  - expand from `200` to `400` when:
    - vector doc-candidate count is still small, or
    - coverage of top BM25 document candidates inside the current vector
      doc-candidate set is clearly weak

### Current recommended thresholds

These are not final API defaults yet. They are the current SQL-stage
working thresholds:

- first pass: `vector_k = 200`
- second pass: `vector_k = 400`
- do not automatically expand to `800` in the default path

Suggested expansion conditions for the current implementation phase:

- expand to `400` if:
  - filtered vector doc-candidate count is below roughly
    `10 * final_k`, or
  - main-table BM25 has filtered hits but fewer than about `3` of the
    top lexical winners are already represented in the current vector
    doc-candidate set

This rule is intentionally simple. It captures the observed behavior
without prematurely hard-coding a more complex planner.

### What the current evaluation showed

Observed query families:

- general mental-health policy queries
- housing / tenants / eviction policy queries
- wildfire insurance policy queries
- groundwater / drinking-water policy queries
- `ca_leginfo_pubinfo` bill-filtered mental-health queries
- `ca_sos_vig` multilingual voter-guide queries

The main pattern was:

- `200 -> 400` often helps for general or lexical-heavy legal queries
- `400 -> 800` is much more conditional and does not justify being the
  default path
- `ca_sos_vig` style queries were already top-k stable at `200`

So the current design direction is:

- keep `200` as the cheap default probe budget
- allow one normal expansion step to `400`
- leave `800` for explicit high-recall or later source-specific work
