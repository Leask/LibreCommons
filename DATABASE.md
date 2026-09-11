# Database Design

This repository now assumes one active PostgreSQL schema:

- `commons`

The application does not query older layouts such as `public.*`,
`sage_us_ca.*`, or stage-based document pipelines. Offline corpus release
adapters may read these sources into isolated, validated `commons` candidates;
they are not runtime compatibility or request-time schema creation.

## Ownership model

There are three kinds of tables:

- corpus tables
  - preloaded dataset state required by the API
- runtime operational tables
  - created by bootstrap SQL and verified by the API or hamster at startup
- shared operational tables
  - owned by bootstrap SQL, then used by request and worker paths

## Corpus tables

### arXiv

- `commons.data_arxiv`
  - main arXiv document table
  - includes text fields such as `title`, `abstract`, `introduction`
  - includes `publish_date INTEGER NOT NULL`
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
- `commons.data_pubmed_journals`
  - journal lookup table
- `commons.data_pubmed_citation`
  - citation edges from `by_pmcid` to cited `pmcid`, `pmid`, or `doi`
  - supports rebuilding PubMed reference, citation, and impact metrics

### policy

- `commons.data_policy_<key>`
  - one flattened document table per corpus below
  - public ID contract is `Policy:<code>:<uuid>`; existing IDs are preserved
  - full text lives in `text_content`
  - `publish_date INTEGER NULL`
- `commons.data_policy_<key>_chunks`
  - precomputed text chunks, linked through `policy_<key>_doc_id`
  - ordinal, exact Unicode character offsets and content length are retained
- `commons.data_policy_issuing_body`
  - issuing-body dimension
- `commons.data_policy_jurisdiction`
  - jurisdiction dimension
- `commons.data_policy_source`
  - source dimension

| Key | Public code | Scope |
|---|---|---|
| ca / tx / wa | US-CA / US-TX / US-WA | California / Texas / Washington |
| fl | US-FL | Florida |
| miami | US-FL-MIAMI | City of Miami |
| miami_dade | US-FL-MIAMI-DADE | Miami-Dade County |
| us | US | Selected federal guidance captured by the Florida source |
| sg | SG | Singapore |
| uk | UK | United Kingdom, including public-register records |
| kz | KZ | Kazakhstan, including the distinct AIFC regime |
| eaeu | EAEU | Eurasian Economic Union |
| eu | EU | Historical EUR-Lex snapshot, not a current-law feed |
| unsc | UN | Security Council resolutions, drafts and meeting records |

`lib/policy_catalog.py` is the shared registry for identifiers, queries,
readiness checks and sitemaps. The actual document jurisdiction can differ
from the routing code: AIFC uses a `Policy:KZ:*` ID while retaining `KZ-AIFC`
in metadata. These are not interchangeable legal regimes.

Each released document has one selected valid language/version and matching
full text/chunks. English is preferred; other languages are retained when no
valid English representation exists. Known non-indexable shells and failed
extractions are excluded. Missing publication dates remain NULL; effective,
expiry and extraction dates do not substitute for publication. `bindingness`
supports `unknown` where the source does not establish legal effect.

Historical relations, source aliases and selection provenance are retained in
JSON metadata rather than reconstructing the legacy ingestion table hierarchy.
See [the September release record](docs/policy-corpus-release-2026-09.md) for
preparation, transport, validation and deployment status.

## Runtime operational tables

### API runtime state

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

### Hamster / OAI worker state

- `commons.sys_oai`
  - OAI cursor and completion state by worker and date

## Shared operational tables

### On-the-fly document chunk state

- `commons.sys_chunks`
  - used for arXiv and PubMed on-the-fly analysis preparation
  - chunk rows are ephemeral operational state

### Upstream rate-limiting / gate state

- `commons.sys_locks`
  - shared upstream gating state used by external fetch paths

## Important invariants

- `publish_date` is stored as integer `YYYYMMDD`
  - missing month/day components may be encoded as `00`
- public IDs are source-prefixed or authority-prefixed
  - `arXiv:*`
  - `PMCID:PMC*`
  - `PMID:*`
  - `Policy:<registered-jurisdiction>:*`
- policy chunk IDs are internal only
- `commons.sys_chunks` is safe to clear and rebuild on demand
- `commons.sys_cache` is an operational cache, not source-of-truth data

## Extension expectations

The query runtime requires II42. arXiv, PubMed, policy documents, and chunks
all use the same `ii42_query(...)` product entry point. Field-aware indexes
score title/abstract or title/description fields. Unfiltered arXiv and PubMed
retrieval uses the planner-native scalar overload. Filtered retrieval uses the
structured-predicate overload so II42 ranks inside the exact metadata scope;
PostgreSQL remains the MVCC predicate resolver for unsupported same-root
scopes. Document-local chunk search uses a statement-local `tid[]` scope
because it already starts from one exact document row set.

Query-time semantic matching is owned by II42 and its shared runtime. Fresh
deployments do not need separate vector columns or VectorChord retrieval
indexes.

The SQL filter contract is:

- arXiv: `publish_date`, `categories`, and `organizations`
- PubMed: raw publication dates, generated interval bounds, `categories`,
  `journal_title`, and `nlm_ta`
- system and policy chunks: the corpus-specific document ID

The runtime also ensures smaller operational dependencies when possible:

- `pgcrypto`
- `citext`

## Initialization policy

For a fresh database, provision the current schema shape directly:

1. Run
   [scripts/bootstrap_commons_schema.sql](scripts/bootstrap_commons_schema.sql)
   to create extensions, `commons`, types, tables, defaults, and sequences.
2. Load corpus data.
3. Run
   [scripts/bootstrap_commons_indexes.sql](scripts/bootstrap_commons_indexes.sql)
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
  - validates required runtime relations and II42 query readiness
- `python3 -m hamster`
  - connects to PostgreSQL
  - validates required runtime relations before starting workers

Runtime code does not create tables or indexes lazily. Bootstrap SQL owns the
database shape; service startup only fails fast when required objects are
missing.

Legacy migration scripts are intentionally removed from the active project.
Provision new environments in the current schema shape instead of trying to
upgrade legacy layouts in place.
