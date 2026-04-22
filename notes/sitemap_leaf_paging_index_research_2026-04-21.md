# Sitemap Leaf Paging Index Research (2026-04-21)

## Scope

This note records the live database investigation behind the current sitemap
leaf-page ordering strategy in `api/sitemaps.py`.

The common leaf query shape is:

```sql
SELECT <id>::text AS value, <lastmod> AS lastmod
FROM commons.<table>
WHERE publish_date IS NOT NULL
  AND publish_date > 0
  AND publish_date = <bucket>
ORDER BY <dataset-specific identifier>
LIMIT 1000 OFFSET 0;
```

The structural sitemap layers (`dataset/year/month/day/index.xml`) are already
cheap. The research here focused only on the concrete leaf pages
(`.../{page}.xml`), where a single `publish_date` bucket may contain tens of
thousands of rows.

## Final Decisions

### arXiv

Problem:

- `publish_date` buckets such as `20250500` can hold around 25k rows.
- `id` is `citext`.
- `ORDER BY id` did not align cleanly with the useful index order.

Retained solution:

1. Keep the simple count/range index:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_arxiv__publish_date__idx
ON commons.data_arxiv (publish_date);
```

2. Order leaf pages by `id::text` in the sitemap query.

3. Keep the expression index that matches the leaf ordering path:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_arxiv__publish_date__id_text__include_updated_at__idx
ON commons.data_arxiv (publish_date, (id::text))
INCLUDE (updated_at)
WHERE publish_date > 0;
```

Observed live result after the retained change:

- Heavy bucket: `20250500` with `24878` rows.
- Leaf plan:
  - `Index Scan using data_arxiv__publish_date__id_text__include_updated_at__idx`
  - no extra sort
- Leaf SQL execution: about `18.4 ms`
- Count SQL execution: about `5.1 ms`

Retained indexes:

- `data_arxiv__publish_date__idx` (`24 MB`)
- `data_arxiv__publish_date__id_text__include_updated_at__idx` (`113 MB`)

Rejected:

- Plain `(publish_date, id)` style variants without `id::text` alignment.
- Those did not materially change the live plan.

### PubMed

Problem:

- `publish_date` buckets such as `20230000` can hold around 22k rows.
- `pmcid` is `bigint`.
- Before optimization, PostgreSQL used:
  - `Bitmap Heap Scan` on `data_pubmed__publish_date__idx`
  - then `Sort Key: pmcid`

Baseline on live data before the new index:

- Heavy bucket: `20230000` with `22222` rows.
- Leaf SQL execution: about `147.9 ms`

Retained solution:

1. Keep the simple count/range index:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_pubmed__publish_date__idx
ON commons.data_pubmed (publish_date);
```

2. Add the covering leaf-order index:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS
    data_pubmed__publish_date__pmcid__include_updated_at__idx
ON commons.data_pubmed (publish_date, pmcid)
INCLUDE (updated_at)
WHERE publish_date > 0;
```

Observed live result after the retained change:

- Leaf plan:
  - `Index Only Scan using`
    `data_pubmed__publish_date__pmcid__include_updated_at__idx`
  - no extra sort
  - no heap fetches
- Leaf SQL execution: about `1.8 ms`
- Count SQL execution: about `4.5 ms`

Retained indexes:

- `data_pubmed__publish_date__idx` (`48 MB`)
- `data_pubmed__publish_date__pmcid__include_updated_at__idx` (`271 MB`)

Reason to keep both:

- The simple `publish_date` index is still the cleanest path for `COUNT(*)`.
- The composite covering index is the correct path for leaf-page ordering.

### policy_ca

Problem check:

- `id` is `uuid`.
- Heavy bucket sizes are small.

Observed live result:

- Heavy bucket: `20250226` with `169` rows.
- Current plan:
  - `Index Scan using data_policy_ca__publish_date__idx`
  - tiny in-memory sort on `id`
- Leaf SQL execution: about `1.8 ms`

Decision:

- No additional sitemap leaf index is justified right now.
- Keep the current indexes:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__publish_date__idx
ON commons.data_policy_ca (publish_date);

CREATE INDEX CONCURRENTLY IF NOT EXISTS data_policy_ca__id_include_extracted_at__idx
ON commons.data_policy_ca (id)
INCLUDE (extracted_at);
```

## Practical Rule

For sitemap leaf pages, an extra covering index is only worth keeping when all
of the following are true:

1. A single `publish_date` bucket can become large.
2. The leaf query sorts inside that bucket.
3. The composite index matches the actual ordering expression used by the
   query.

That is true for:

- arXiv (`publish_date`, `id::text`)
- PubMed (`publish_date`, `pmcid`)

That is not currently true for:

- `policy_ca`

## Operational Note

These live index builds were performed without interrupting other concurrent
index maintenance work. If another `CREATE INDEX CONCURRENTLY` was already
running, the correct behavior was to wait rather than cancel unrelated
maintenance.
