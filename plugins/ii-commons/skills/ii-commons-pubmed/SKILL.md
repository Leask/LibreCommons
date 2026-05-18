---
name: ii-commons-pubmed
description: Search PubMed and PMC through II-Commons and retrieve biomedical article metadata or markdown. Use for clinical evidence, biomedical literature review, treatments, trials, drug research, public health, life sciences, PMCID or PMID lookup, and detailed PubMed article analysis.
---

# II-Commons PubMed

Use this skill for PubMed / PMC research retrieval. Prefer the `query_pubmed` MCP tool. Use `../../scripts/iic_rest.py` only when MCP tools are unavailable.

## Workflow

1. Search with biomedical phrasing.
- Use `topic` as a concise clinical or biomedical query.
- Use `max_results` between 5 and 20 unless the user asks for a different size.
- Keep `refine_query=true` and `rerank=true` for REST/MCP calls unless debugging retrieval behavior.

2. Apply hard filters carefully.
- `categories`: use article-type filters such as `Clinical Trial`, `Meta-Analysis`, `Review`, `Research Article`, `Case Report`, or `Editorial`.
- Do not pass corpus names like `PubMed`, `PMC`, `PubMed Central`, or `biomedical literature` as categories.
- `journal`: use only when the user asks for specific journals.
- `date_range_start` and `date_range_end`: integer dates in `YYYYMMDD`, `YYYYMM00`, or `YYYY0000` shape depending on precision.

3. Read markdown when needed.
- Fetch markdown for detailed article analysis, methods/results extraction, evidence comparison, or when the user gives a `PMCID`, `PMID`, or `DOI`.
- Do not fetch full text for every result by default. Select the most relevant articles first.

4. Report with identifiers.
- Prefer returned `PMCID:PMC...` identifiers when available.
- Use `PMID:<pmid>` when no PMCID is available.
- Preserve DOI values separately when returned.

## Safety Boundary

For medical or clinical questions, present findings as literature evidence. Do not give diagnosis, treatment instructions, or patient-specific medical advice.

## MCP Shape

Typical `query_pubmed` arguments:

```json
{
  "topic": "GLP-1 receptor agonist cardiovascular outcomes",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "categories": ["Clinical Trial", "Meta-Analysis"]
  }
}
```

Typical markdown call:

```json
{
  "identifier": "PMCID:PMC4299949"
}
```

## REST Fallback

```bash
python3 plugins/ii-commons/scripts/iic_rest.py query-pubmed "GLP-1 receptor agonist cardiovascular outcomes" --max-results 10 --categories "Clinical Trial,Meta-Analysis"
python3 plugins/ii-commons/scripts/iic_rest.py markdown "PMCID:PMC4299949"
```

Read `../../references/api.md` if you need exact endpoint details or local/staging override instructions.
