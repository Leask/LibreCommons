# Database Design

This repository now assumes one active PostgreSQL schema:

- `commons`

The application no longer supports in-repo migration from older layouts such
as `public.*`, `sage_us_ca.*`, or stage-based document pipelines.

## Ownership model

There are three kinds of tables:

- corpus tables
  - preloaded dataset state required by the API
- runtime operational tables
  - created automatically by the API or hamster
- lazy shared tables
  - created on demand when a feature is first used

## Corpus tables

### arXiv

- `commons.data_arxiv`
  - main arXiv document table
  - includes text fields such as `title`, `abstract`, `introduction`
  - includes `publish_date INTEGER NOT NULL`
  - includes `vector rabitq8(256)` for main-document retrieval
- `commons.data_arxiv_organizations`
  - normalized organization metadata referenced by the arXiv ingestion path

### PubMed

- `commons.data_pubmed`
  - main PubMed / PMC document table
  - `pmcid BIGINT NOT NULL`
  - `pmid BIGINT NULL`
  - text fields include `title`, `abstract`, `introduction`
  - includes `publish_date INTEGER NOT NULL`
  - includes `reference_count INTEGER NOT NULL DEFAULT 0`
  - includes `citation_count INTEGER NOT NULL DEFAULT 0`
  - includes `citation_score REAL NOT NULL DEFAULT 0`
  - includes `impact_score REAL NOT NULL DEFAULT 0`
  - includes `impact_meta JSONB NOT NULL DEFAULT '{}'::jsonb`
  - includes `vector rabitq8(256)` for main-document retrieval
- `commons.data_pubmed_journals`
  - journal lookup table
- `commons.data_pubmed_citation`
  - citation edges from `by_pmcid` to cited `pmcid`, `pmid`, or `doi`
  - supports rebuilding PubMed reference, citation, and impact metrics

### policy_ca

- `commons.data_policy_ca`
  - main California policy document table
  - public ID contract is `policy:us-ca:<uuid>`
  - full text lives in `text_content`
  - `publish_date INTEGER NULL`
- `commons.data_policy_ca_chunks`
  - precomputed policy chunks
  - includes `vector rabitq8(256) NOT NULL`
- `commons.data_policy_issuing_body`
  - issuing-body dimension
- `commons.data_policy_jurisdiction`
  - jurisdiction dimension
- `commons.data_policy_source`
  - source dimension

### Experimental / non-runtime

- `commons.data_policy_ca_chunks_reordered_exp`
  - currently present in the database but not part of the supported runtime
    contract
  - includes `vector rabitq8(256) NOT NULL`

## Runtime operational tables

### Created by API startup

- `commons.agent_sessions`
  - A2A / chat session registry
- `commons.agent_history`
  - persisted user/agent exchanges
- `commons.user_keys`
  - API key registry
- `commons.user_usage`
  - usage counters by user and period
- `commons.user_usage_limits`
  - plan and quota limits
- `commons.sys_cache`
  - query result cache
  - `query` is `citext`

### Created by hamster / OAI workers

- `commons.sys_oai`
  - OAI cursor and completion state by worker and date

## Lazy shared tables

### On-the-fly document chunk state

- `commons.sys_chunks`
  - used for arXiv and PubMed on-the-fly analysis preparation
  - chunk rows are ephemeral operational state
  - invariant: `vector rabitq8(256) NOT NULL`

### Upstream rate-limiting / gate state

- `commons.sys_locks`
  - shared upstream gating state used by external fetch paths

## Important invariants

- `publish_date` is stored as integer `YYYYMMDD`
  - missing month/day components may be encoded as `00`
- public IDs are source-prefixed
  - `arxiv:*`
  - `pubmed:PMC*`
  - `policy:us-ca:*`
- policy chunk IDs are internal only
- `commons.sys_chunks` is safe to clear and rebuild on demand
- `commons.sys_cache` is an operational cache, not source-of-truth data

## Extension expectations

The query runtime requires II42. arXiv, PubMed, policy documents, and chunks
all use the same `ii42_search(...)` product entry point. Field-aware indexes
score title/abstract or title/description fields; metadata `INCLUDE` columns
provide exact filtered top-k without a separate search lifecycle.

Existing `rabitq8` columns are retained as ingestion compatibility data, but
fresh deployments do not build VectorChord query indexes. Query-time semantic
encoding is owned by II42 and its shared runtime.

The scope contract is:

- arXiv: `publish_date`, `categories`, and `organizations`
- PubMed: raw and normalized publication-date bounds, `categories`,
  `journal_title`, and `nlm_ta`
- system and policy chunks: the corpus-specific document ID

The runtime also ensures smaller operational dependencies when possible:

- `pgcrypto`
- `citext`

## Initialization policy

For a fresh database, provision the current schema shape directly:

1. Run
   [scripts/bootstrap_commons_schema.sql](/Users/leask/Documents/II/commons-dev/scripts/bootstrap_commons_schema.sql)
   to create extensions, `commons`, types, tables, defaults, and sequences.
2. Load corpus data.
3. Run
   [scripts/bootstrap_commons_indexes.sql](/Users/leask/Documents/II/commons-dev/scripts/bootstrap_commons_indexes.sql)
   to create constraints, foreign keys, metadata indexes, trigram indexes,
   and II42 unified posting indexes.
4. Run `ANALYZE`, or for full restores use
   `vacuumdb --analyze-in-stages --dbname="$POSTGRES_DB"`.

For an empty test database without corpus data, run only the schema file. The
Semantic II42 indexes in the indexes file are intended to be built after data
loading.

Runtime initialization remains narrow:

- `python3 -m api`
  - connects to PostgreSQL
  - ensures session, key, usage, and cache tables
- `python3 -m hamster`
  - connects to PostgreSQL
  - ensures `commons.sys_oai` through the active OAI worker path
- runtime fetch/chunk paths
  - ensure `commons.sys_chunks` and `commons.sys_locks` lazily

Legacy migration scripts are intentionally removed from the active project.
Provision new environments in the current schema shape instead of trying to
upgrade legacy layouts in place.
