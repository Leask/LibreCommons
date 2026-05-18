---
name: ii-commons
description: Use II-Commons as the unified retrieval entrypoint for arXiv, PubMed, and policy corpora. Use when the user wants to search papers or policy documents, monitor a topic, compare scientific evidence or jurisdictional rules, fetch document metadata, inspect corpus freshness, or retrieve full-document markdown from II-Commons.
---

# II-Commons

Use this as the top-level router for II-Commons retrieval. Prefer the `ii-commons` MCP tools when available. If MCP tools are unavailable, use the REST fallback script at `../../scripts/iic_rest.py`.

## Routing

1. Choose the corpus.
- arXiv: computer science, AI, ML, systems, robotics, math, statistics, physics, and preprint-oriented research.
- PubMed: biomedical, clinical, life-science, public-health, drug, treatment, trial, review, and PMC article questions.
- Policy: California, Texas, and Washington policy or legal-text questions, jurisdiction comparison, state rules, and regulatory or legislative document lookup.
- If the user asks across multiple corpora, search each relevant corpus and compare results explicitly.

2. Search before reading full documents.
- Start with search unless the user already gave a unified identifier.
- Use returned metadata first: `id`, `title`, `abstract`, `authors`, `publish_date`, `journal`, `categories`, `url_source`, and `url_markdown`.
- Fetch markdown only when the answer requires document-level analysis, detailed summarization, methods/results extraction, or quote-level grounding.

3. Keep filters conservative.
- Apply category, journal, organization, or date filters only when the user asks for them or the value is unambiguous.
- Prefer recall for exploratory research. Narrow later after seeing initial results.

4. Preserve unified identifiers.
- arXiv papers use `arXiv:<paper_id>`.
- PubMed articles use `PMCID:PMC<pmcid>` when available, otherwise `PMID:<pmid>`.
- Policy documents use canonical IDs like `policy:us-ca:<uuid>`, though search results may also surface `Policy:US-CA:<uuid>`.
- DOI lookups use `DOI:<doi>`.
- Use these IDs for metadata and markdown retrieval.

## Freshness

When the user asks whether the data is current, asks for "latest" coverage, or asks to monitor a topic, call `get_knowledge_cutoff` first and state the corpus cutoff before interpreting results.

## MCP Calls

Use these MCP tools when present:

- `query_arxiv`
- `query_pubmed`
- `query_policy`
- `get_document_markdown`
- `get_knowledge_cutoff`

Read `../../references/api.md` only when you need exact REST payloads, fallback commands, or identifier details.

## REST Fallback

When MCP tools are unavailable, use:

```bash
python3 plugins/ii-commons/scripts/iic_rest.py query-arxiv "CUDA graph optimization for LLM inference" --max-results 10
python3 plugins/ii-commons/scripts/iic_rest.py query-pubmed "GLP-1 receptor agonist cardiovascular outcomes" --max-results 10
python3 plugins/ii-commons/scripts/iic_rest.py query-policy "state overtime rule for agricultural workers" --max-results 10 --jurisdictions US-CA
python3 plugins/ii-commons/scripts/iic_rest.py markdown "arXiv:2501.01234"
python3 plugins/ii-commons/scripts/iic_rest.py cutoff
```

Set `II_COMMONS_API_ROOT` for local or staging services. Set `II_COMMONS_API_KEY` only when a deployment requires bearer-token auth.

## Related Skills

- arXiv-specific workflow: [ii-commons-arxiv](../ii-commons-arxiv/SKILL.md)
- PubMed-specific workflow: [ii-commons-pubmed](../ii-commons-pubmed/SKILL.md)
- Policy-specific workflow: [ii-commons-policy](../ii-commons-policy/SKILL.md)
