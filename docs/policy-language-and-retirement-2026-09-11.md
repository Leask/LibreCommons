# English-first search and retired policy tables

This follow-up restores English as the default search language and removes
only policy datasets already replaced by the September release. It does not
select documents for deletion by age or publication date.

## Search language

Agent arXiv/PubMed topics use English. Policy topics also default to English,
with original-language legal terms, titles or quotations retained when useful.
Exact document titles, proper names, identifiers and citations are preserved.
The reply language remains that of the user's latest message.

The fast-model refiner shares the same default. Only the policy query path
enables its internal original-language option. This is not a new public API
parameter. Caller-supplied REST/MCP queries with refinement disabled remain
unchanged; refinement failure still logs a warning and uses the original query
without retrying. The language rule does not add another model call.

Verification covers routing of that internal option for all three source
modules, real fast-model refinements, and live A2A Chinese questions for
arXiv, PubMed and KZ with tool-input and answer-language assertions.

## Exact deletion scope

The publication audit `commons.policy_release_renames_r260908` identifies
these four former serving tables by both name and OID:

| Table in commons | OID | Rows |
| --- | ---: | ---: |
| data_policy_ca_previous_r260908 | 17987 | 767,299 |
| data_policy_ca_chunks_previous_r260908 | 18033 | 4,377,668 |
| data_policy_wa_previous_r260908 | 18168 | 453,505 |
| data_policy_wa_chunks_previous_r260908 | 18214 | 2,764,746 |

Only their own chunks reference these old document tables. No current serving
table has an incoming FK to them; no view or materialized view references
their retired names. Deletion must recheck the identities and use `RESTRICT`,
not `CASCADE`, after the new application passes deployment acceptance.

Original Sage datasets on Elm, current serving datasets, source/jurisdiction/
issuing-body tables, pilot data, quality quarantines and publication audits
are outside this deletion scope. Old document/index age is not a deletion rule.

## Backup

An exact four-table PostgreSQL directory-format backup completed on the AWS
primary at 05:00:30 UTC. `pg_restore` decoded the entire archive successfully;
the table of contents and per-member SHA-256 digests are retained. The archive
contains table data, constraints, triggers and index definitions; it does not
copy physical index files.

- Primary: `/data/commons-policy-r260908/retired-serving-20260911`
- Elm destination: `/Volumes/Calf/commons-policy-r260908/retired-serving-20260911`

Before deletion, require successful transfer, matching archive checksums and
a full archive decoding check on Elm. The publication's rename-only rollback
will no longer be available once the retired tables are dropped; the verified
archive and retained release audit provide the recovery material instead.

## Completion evidence

Full regression passed: **567 tests in 435.72 seconds**, completed at
05:18:32 UTC. It includes real primary/standby queries, temporary-service
REST/MCP/A2A tests, live LLM flows and worker tests. The focused source-wrapper
checks also passed (57 tests).

The first full run exposed an event-loop lifecycle error in the new direct
refiner test harness. Its shared Azure client was reused after the test loop
closed. The harness now keeps those calls on one loop and closes its client
on that same loop; production client behavior was not changed. The subsequent
complete run passed, including all six new live language cases.

Deployment acceptance, verified Elm backup and deletion evidence will be
recorded here after each completes.
