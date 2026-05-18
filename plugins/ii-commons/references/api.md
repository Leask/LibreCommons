# II-Commons API Reference

Default API root:

```text
https://commons.kalos.art
```

Override the root with `II_COMMONS_API_ROOT` when using a local or staging service.

## Preferred MCP Tools

When the `ii-commons` MCP server is available, prefer these tools:

- `query_arxiv`: search arXiv papers.
- `query_pubmed`: search PubMed / PMC articles.
- `query_policy`: search California, Texas, and Washington policy documents.
- `get_document_markdown`: fetch markdown by unified identifier.
- `get_knowledge_cutoff`: inspect corpus freshness.

The MCP query arguments mirror the REST payloads below.

## REST Fallback

Use these endpoints when MCP tools are unavailable.

### Search arXiv

`POST /api/query/arxiv`

```json
{
  "topic": "CUDA graph optimization for LLM inference",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "categories": ["cs.LG", "cs.DC"],
    "organizations": ["NVIDIA"],
    "date_range_start": 20240101,
    "date_range_end": 20260515
  }
}
```

Omit filters unless the user explicitly asks for them or the value is unambiguous. Use arXiv category IDs such as `cs.AI`, `cs.CL`, `cs.CV`, `cs.LG`, and `stat.ML`.

### Search PubMed

`POST /api/query/pubmed`

```json
{
  "topic": "GLP-1 receptor agonist cardiovascular outcomes",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "categories": ["Clinical Trial", "Meta-Analysis"],
    "journal": ["The Lancet"],
    "date_range_start": 20200101,
    "date_range_end": 20260515
  }
}
```

Use `categories` for article-type filters only. Do not pass corpus names such as `PubMed`, `PMC`, or `PubMed Central`.

### Search Policy

`POST /api/query/policy`

```json
{
  "topic": "state overtime rule for agricultural workers",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "jurisdictions": ["US-CA"],
    "snippet_chars": 280
  }
}
```

Use `jurisdictions` only with supported values: `US-CA`, `US-TX`, `US-WA`.
Omit it for cross-state exploratory search.

### Metadata

`GET /api/meta/{identifier}`

Supported identifiers:

- `DOI:<doi>`
- `arXiv:<paper_id>`
- `PMCID:PMC<pmcid>`
- `PMID:<pmid>`
- `policy:us-ca:<uuid>`
- `policy:us-tx:<uuid>`
- `policy:us-wa:<uuid>`

### Markdown

`GET /api/markdown/json/{identifier}`

Returns:

```json
{
  "markdown": "# ..."
}
```

Fetch markdown only when the answer requires reading the full document. For ordinary search results, cite or summarize the returned metadata first.

### Freshness

`GET /api/knowledge/cutoff`

Use this when the user asks about data recency, coverage, or whether the arXiv, PubMed, or policy corpora are up to date.
