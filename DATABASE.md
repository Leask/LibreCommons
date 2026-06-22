# Database Design

This repository now assumes one active PostgreSQL schema:

- `commons`

The application no longer supports in-repo migration from older layouts such
as `public.*`, `sage_us_ca.*`, or stage-based document pipelines.

## Ownership model

There are three kinds of tables:

- corpus tables
  - preloaded dataset state required by the API
- runtime ingestion tables
  - source-of-truth rows maintained by hamster-managed sync workers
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

## Bootstrap-managed ingestion tables

### GitHub repo sources

- `commons.data_github_repo`
  - tracked GitHub repo configuration and sync state
  - one row per configured `owner/repo + branch`
  - stores include/exclude globs and last seen/synced HEAD SHA values
- `commons.data_github_doc`
  - synced Markdown documents for tracked GitHub repos
  - unique per `(repo_id, path)`
  - stores source URLs, raw URL references, Git blob SHA, short
    `content_preview`, and active state
  - `content_hash` mirrors the Git blob object id from the repo tree and is
    used as the cache/chunk version marker; Commons does not compute a
    separate SHA-256 over file contents for GitHub documents
  - full Markdown is stored in the document cache and read back by
    `content_hash`-checked cache lookup; cache misses fetch GitHub raw content
    by indexed `commit_sha` and write it back to the cache
  - GitHub retrieval uses chunk rows in `commons.sys_chunks`; file-level
    vectors are intentionally not stored for GitHub documents
  - supports API lookup by canonical identifier:
    `GitHub:<owner>/<repo>@<branch>:<path>`

These tables are part of the explicit bootstrap schema. Runtime GitHub API and
hamster paths validate that they exist, but they do not create or migrate these
tables.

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
  - used for arXiv, PubMed, and GitHub on-the-fly analysis preparation
  - chunk rows are ephemeral operational state
  - GitHub rows carry a policy-derived `content_hash` based on the source file
    Git blob id and `GITHUB_CHUNK_POLICY_ID` so stale chunks can be detected
    and rebuilt after file or chunking policy updates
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

The runtime assumes the database environment already supports:

- VectorChord `rabitq8` vector storage/indexing used by the corpus tables.
  `vchordrq` indexes should carry source-specific `probes` relation options
  so query behavior does not depend on per-connection GUC state.
- BM25 indexes used by `psql_bm25s`

Current Commons VectorChord `probes` policy, applied on AWS and elm as of
2026-05-10:

| Index | Lists | Probes |
| --- | ---: | ---: |
| `commons.data_arxiv__vector__vchord_idx` | 8000 | 256 |
| `commons.data_pubmed__vector__vchord_idx` | 15000 | 128 |
| `commons.data_policy_ca_chunks__vector__vchord_idx` | 9000 | 128 |
| `commons.data_policy_wa_chunks__vector__vchord_idx` | 6000 | 128 |
| `commons.data_policy_tx_chunks__vector__vchord_idx` | 1000 | 128 |
| `commons.sys_chunks__vector__vchord_idx` | 512 | 128 |

Only arXiv remains at `256`: earlier hybrid-result checks showed `128` changed
the arXiv top-20 candidate tail. PubMed and all chunk-level vector indexes use
`128`, which keeps the vector leg cheaper while preserving the current observed
search behavior.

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
   to create constraints, foreign keys, BM25 indexes, trigram indexes, and
   VectorChord indexes.
4. Run `ANALYZE`, or for full restores use
   `vacuumdb --analyze-in-stages --dbname="$POSTGRES_DB"`.

For an empty test database without corpus data, run only the schema file. The
`psql_bm25s` indexes in the indexes file are intended to be built after data
loading; building them on completely empty tables can fail.

Runtime initialization remains narrow:

- `python3 -m api`
  - connects to PostgreSQL
  - ensures session, key, usage, and cache tables
- `python3 -m hamster`
  - connects to PostgreSQL
  - ensures `commons.sys_oai` through the active OAI worker path
  - writes GitHub sync state only after `commons.data_github_repo` and
    `commons.data_github_doc` have been provisioned by bootstrap SQL
- runtime fetch/chunk paths
  - ensure `commons.sys_chunks` and `commons.sys_locks` lazily

Legacy migration scripts are intentionally removed from the active project.
Provision new environments in the current schema shape instead of trying to
upgrade legacy layouts in place.
