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

Elm verification completed at **05:19:21 UTC**: all four compressed data
members and the table of contents passed SHA-256 verification, followed by
successful full `pg_restore` archive decoding. Transfer used the existing
SSH identity through a temporary agent, which was removed afterward; no
private key was copied to Elm and no firewall rule changed.

The archive is about 7.4 GiB. Recovery also requires the preserved shared
policy dimensions and compatible PostgreSQL/II42 installations. The
publication's rename-only rollback will no longer be available once the
retired tables are dropped; the verified archive and retained release audit
provide the recovery material instead.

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

Application commit: `1e9afafef200a547d2f4365be218f9a41fccca11`.
Sai-dev rebuilt all five canonical Compose services; the three changed
runtime files have identical SHA-256 digests locally and in its API container.
Its public acceptance finished at **05:27:06 UTC: 62/62 passed**.

Example observed tool topics:

- Chinese arXiv question: `graph neural network GPU memory optimization`.
- Chinese PubMed question: `microglia inflammation`.
- KZ question: `защита персональных данных`, combined with English context;
  follow-up chunk search also retained the original legal phrase.

The first answers in all three cases were Chinese, with unified IDs. The KZ
follow-up in English received an English answer, as required by latest-message
language selection.

All deployed environments use that application image:

| Environment | Acceptance | Completed (UTC) |
| --- | ---: | --- |
| `commons.kalos.art` (Sai-dev) | 62/62 | 05:27:06 |
| `commons-aws-dev.ii.inc` | 62/62 | 05:34:18 |
| `commons.ii.inc` | 62/62 | 05:41:10 |

AWS dev build/deployment workflow: [34565619294](https://github.com/Intelligent-Internet/II-Commons-dev/actions/runs/34565619294).
Production reused the identical images: [34566522138](https://github.com/Intelligent-Internet/II-Commons-dev/actions/runs/34566522138).
Argo reported Healthy/Synced with all seven production pods on the new image:
two API, two frontend and three hamster replicas. Existing database, model and
upstream settings were preserved. SG, KZ and EU web document pages also returned
HTTP 200 and contained the expected identifiers.

## Retirement result

The exact four-table transaction committed at **05:42:40 UTC** with WAL fence
`36F/BDB5A970`. It rechecked publication-audit OIDs, all 8,363,218 archived rows,
replacement-table identities and incoming FKs, then dropped the four tables
with `RESTRICT`. All 60 other `commons` tables/views retained their names and
OIDs. The dropped relations and their indexes accounted for 61,432,463,360
bytes (57.21 GiB); concurrent database maintenance means this is not a claim
about the net filesystem free-space change.

At 05:43:03, the standby had replayed through `36F/BEF29BF0`, beyond the fence.
The four retired relations were absent on both nodes. Each node passed the
complete **29/29 index contract/readiness gate** and API runtime-schema checks.
The original source data, current serving corpora, shared dimensions, pilots,
quality quarantines and publication audit were retained.

Post-deletion production acceptance passed **46/46 REST/MCP checks** at
05:44:03, including every public policy corpus and document lookup. Additional
real CA/WA in-document tool queries each returned three nonempty chunks.
The rename-only rollback is now retired; use the verified archive for recovery.

Evidence files:

- `/tmp/commons-language-{sai,dev,prod}-20260911.json`
- `/tmp/commons-language-prod-web-20260911.json`
- `/tmp/commons-retirement-20260911.log`
- `/tmp/commons-retirement-verification-20260911.json`
- `/tmp/commons-language-prod-after-retirement-20260911.json`
- `/tmp/commons-retirement-chunks-20260911.json`

## Remaining operational issue: PubMed index write pressure

Live observation found recurring `ii42 active L0 hard frontier is exhausted
while pending L0 is unsealed` errors. These also occurred in the old
`7df9a083` production workers before this language rollout, and the database
log contains the same error class as early as September 1. They affect PubMed
markdown-worker `updated_at` writes and citation/impact maintenance. Query
readiness remained true and all public acceptance checks passed, so query
readiness alone does not establish write availability.

At 05:22 the PubMed index had 1,024 active L0 pages and 512 pending pages. Its
accelerator-maintenance process had been active since 04:46. Native maintenance
advanced the generation and writes resumed around 05:30, without an engine,
configuration, limit or index change by this task. However, errors recurred by
05:45. In the Sai-dev window 05:30:20–05:45:40, 381 PubMed markdown tasks and
414 impact-maintenance tasks succeeded, but 17 error-level events also occurred.
This is intermittent progress, **not a resolved stability issue**.

This engine-maintenance incident remains open for separate diagnosis; no
application fallback, retry workaround, changed index limit or engine patch
was introduced into this language release. Evidence:
`/tmp/commons-pubmed-maintenance-20260911.json` and
`/tmp/commons-language-worker-window-20260911.json`.
