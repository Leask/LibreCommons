# Hamster Service

`hamster` is the long-running ingestion and maintenance service for the
current II-Commons backend.

It owns metadata harvesting and background maintenance for the live corpora
that still ingest through OAI workflows.

## Current scope

Supported datasets:

- `arxiv`
- `github-sync`
- `pubmed`

Current responsibilities:

- OAI metadata harvesting
- GitHub repo polling and sync
- OAI progress tracking
- vector backfill for arXiv/PubMed rows missing embeddings
- markdown cache backfill
- lightweight operational cleanup

`hamster` is not a generic legacy workflow wrapper. The supported runtime
entrypoint is `python3 -m hamster`.

## Layout

- `service.py`
  - active pipeline assembly and CLI entrypoint
- `scheduler.py`
  - long-running loop
- `reporting.py`
  - dataset selection and dry-run reporting helpers
- `preprocess.py`
  - arXiv/PubMed vector-only preprocessing workers
- `cache.py`
  - markdown cache workers
- `cleanup.py`
  - operational cleanup for shared tables

## Running

Run all supported datasets:

```bash
python3 -m hamster
```

Run a single dataset:

```bash
python3 -m hamster arxiv
python3 -m hamster github-sync
python3 -m hamster pubmed
```

Register one tracked GitHub repo:

```bash
.venv/bin/python -m scripts.register_github_repo owner/repo --branch main
```

Hamster tracks any number of configured GitHub repos. Each sync cycle compares
the configured branch HEAD with the last synced HEAD, then refreshes the repo's
Markdown documents. Unchanged files are skipped by the Git blob SHA exposed in
the repo tree when their current chunks are already ready, while new or changed
files are cached, chunked, embedded, and written to `commons.sys_chunks` before
the sync is marked complete. Deleted files are marked inactive.

Set `GITHUB_TOKEN` for authenticated GitHub API limits when syncing private
repos or larger public repos. The default GitHub sync interval and request gate
are conservative for unauthenticated API limits.

Reset OAI cursor progress before a full re-harvest:

```bash
python3 -m hamster reset
```

Verbose logging:

```bash
python3 -m hamster --verbose
```

## Database ownership

Hamster assumes corpus and GitHub ingestion tables already exist in `commons`.
Provision them through the bootstrap SQL before running `github-sync`.

It writes or maintains:

- `commons.data_github_repo`
  - tracked GitHub repo configuration and sync state
- `commons.data_github_doc`
  - synced Markdown documents for tracked repos
- `commons.sys_oai`
  - OAI cursor / completion state

It also exercises shared operational paths that may lazily ensure:

- `commons.sys_chunks`
- `commons.sys_cache`
- `commons.sys_locks`

## Operational notes

- arXiv harvesting is metadata-first. Full markdown and chunk prep are handled
  by later worker paths or on-the-fly analysis paths.
- GitHub repo ingestion polls configured repos, compares tracked branch HEAD
  values, and uses per-file Git blob ids to skip redundant raw fetches, cache
  writes, and chunk rebuilds. New or changed files are prepared for chunk-first
  search during sync rather than during user query requests.
- PubMed harvesting includes the active PMC OAI routes used by the current
  runtime.
- Cleanup is operational, not a historical stage-based migration tool.
- Upstream request gates are scoped by egress identity by default for
  public-IP-limited upstreams. The public egress address is resolved at
  startup through `https://ifconfig.me/ip`; startup fails if it cannot be
  resolved. Use `UPSTREAM_EGRESS_ID` only when the deployment has a known
  stable NAT or egress gateway identity.
- Vector and markdown cache workers run once per applicable dataset per
  hamster process.
  Upstream gates and shared DB claims coordinate throughput across deployments.
  OAI harvesters remain single-worker per dataset because their cursor and
  resumption-token chains are sequential.

## Testing

Run hamster-focused tests:

```bash
pytest -q tests/hamster
```

Useful focused subsets:

```bash
pytest -q tests/hamster/test_service.py
pytest -q tests/hamster/test_cleanup.py
pytest -q tests/hamster/test_preprocess.py
pytest -q tests/hamster/test_cache.py
```
