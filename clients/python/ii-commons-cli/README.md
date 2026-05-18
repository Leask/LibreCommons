# II-Commons CLI

Official Python CLI for the hosted II-Commons retrieval service.

Default API root:

```text
https://commons.ii.inc
```

The CLI provides a stable user-facing command for:

- arXiv search
- PubMed / PMC search
- policy search
- metadata lookup
- markdown retrieval
- corpus freshness checks

Install from this subdirectory with a tool-oriented installer such as `uv` or
`pipx`.

Example commands:

```bash
ii-commons query arxiv "CUDA graph optimization for LLM inference" --max-results 10
ii-commons query pubmed "GLP-1 receptor agonist cardiovascular outcomes" --max-results 10
ii-commons query policy "state overtime rule for agricultural workers" --max-results 10 --jurisdictions US-CA
ii-commons markdown "PMCID:PMC4299949"
ii-commons cutoff
```
