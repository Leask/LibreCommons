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

Preferred, once the package is published:

```bash
uv tool install ii-commons-cli
```

or:

```bash
pipx install ii-commons-cli
```

Until package publication, install from this repository subdirectory:

```bash
uv tool install 'git+ssh://git@github.com/Intelligent-Internet/II-Commons-dev.git#subdirectory=clients/python/ii-commons-cli'
```

or:

```bash
pipx install 'git+ssh://git@github.com/Intelligent-Internet/II-Commons-dev.git#subdirectory=clients/python/ii-commons-cli'
```

Verify:

```bash
ii-commons --help
```

Example commands:

```bash
ii-commons query arxiv "CUDA graph optimization for LLM inference" --max-results 10
ii-commons query pubmed "GLP-1 receptor agonist cardiovascular outcomes" --max-results 10
ii-commons query policy "state overtime rule for agricultural workers" --max-results 10 --jurisdictions US-CA
ii-commons markdown "PMCID:PMC4299949"
ii-commons cutoff
```
