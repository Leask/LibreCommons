# PubMed Impact Maintenance

PubMed impact maintenance is intentionally incremental. The worker handles one
article per cycle, updates `updated_at`, and relies on repeated passes to make
graph-derived scores converge over time.

## Stored Fields

`commons.data_pubmed` stores only fields that are useful for filtering,
sorting, or API output:

- `reference_count integer not null default 0`
- `citation_count integer not null default 0`
- `citation_score real not null default 0`
- `impact_score real not null default 0`
- `impact_meta jsonb not null default '{}'::jsonb`

Intermediate values such as citation rate and formula version live in
`impact_meta`. They are not indexed. If one of those values becomes part of a
hot query path, promote it to a first-class column in a later migration.

## Worker Pipeline

For each selected PubMed article, the maintenance worker computes the pipeline
from lower-level facts upward:

1. Count outgoing references from `commons.data_pubmed_citation`.
2. Count incoming citations from `commons.data_pubmed_citation`.
3. Recompute `citation_score` from the current scores of incoming citing
   articles.
4. Recompute `impact_score` from citation count, article age, and
   `citation_score`.
5. Write all values and update `updated_at`.

Counts are monotonic: if the graph-derived count is lower than the value
already stored on the article, the stored value is kept. This avoids erasing
future external or richer citation data. Graph scores are overwritten because
iterative convergence needs values to move both up and down.

The first citation graph formula is:

```text
citation_score(i) =
    0.15 + 0.85 * sum(
        citation_score(j) / max(reference_count(j), 1)
    )

where j cites i
```

The first impact score is a conservative internal ranking signal:

```text
impact_score =
    ln(1 + citation_count)
  + 0.25 * ln(1 + citation_score)
  + 0.10 * citation_rate
```

This is not exposed as a formal bibliometric standard. It is a search ranking
feature that can later be replaced or augmented by an RCR-style normalized
metric after enough graph maintenance has completed.

## Future Ranking Switch

Do not switch PubMed query ranking to `impact_score` until the worker has made
at least one broad pass through the corpus and score distribution has been
checked.

The intended future query shape is:

```text
final_score =
    semantic_score * semantic_weight
  + bm25_score * lexical_weight
  + impact_score * impact_weight
```

Start with a small `impact_weight`, around `0.10`, and keep recency as a
query-intent-specific boost rather than a permanent replacement for impact.
