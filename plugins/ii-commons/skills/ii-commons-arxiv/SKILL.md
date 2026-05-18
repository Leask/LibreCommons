---
name: ii-commons-arxiv
description: Search arXiv through II-Commons and retrieve arXiv paper metadata or markdown. Use for AI, ML, computer science, systems, robotics, math, statistics, physics, preprint discovery, literature scans, topic monitoring, and detailed arXiv paper analysis.
---

# II-Commons arXiv

Use this skill for arXiv-focused research retrieval. Prefer the `query_arxiv` MCP tool. Use `../../scripts/iic_rest.py` only when MCP tools are unavailable.

## Workflow

1. Search with the broadest useful topic.
- Use `topic` as a concise natural-language query.
- Use `max_results` between 5 and 20 unless the user asks for a different size.
- Keep `refine_query=true` and `rerank=true` for REST/MCP calls unless debugging retrieval behavior.

2. Apply hard filters only when justified.
- `categories`: use arXiv category IDs such as `cs.AI`, `cs.CL`, `cs.CV`, `cs.DC`, `cs.LG`, `cs.RO`, `cs.SE`, `stat.ML`.
- `organizations`: use only when the user names an organization and accepts narrower recall.
- `date_range_start` and `date_range_end`: integer dates in `YYYYMMDD`, `YYYYMM00`, or `YYYY0000` shape depending on precision.

3. Read markdown when needed.
- Fetch markdown when the user asks for a paper summary, methodology review, result extraction, limitation analysis, or cross-paper comparison requiring full text.
- Do not fetch markdown for every search hit by default. Pick the most relevant documents first.

4. Report with identifiers.
- Preserve each returned `arXiv:<paper_id>` identifier.
- Include source URLs when useful for traceability.

## MCP Shape

Typical `query_arxiv` arguments:

```json
{
  "topic": "CUDA graph optimization for LLM inference",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "categories": ["cs.LG", "cs.DC"]
  }
}
```

Typical markdown call:

```json
{
  "identifier": "arXiv:2501.01234"
}
```

## REST Fallback

```bash
python3 plugins/ii-commons/scripts/iic_rest.py query-arxiv "CUDA graph optimization for LLM inference" --max-results 10 --categories cs.LG,cs.DC
python3 plugins/ii-commons/scripts/iic_rest.py markdown "arXiv:2501.01234"
```

Read `../../references/api.md` if you need exact endpoint details or local/staging override instructions.
