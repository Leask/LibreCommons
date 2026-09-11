# Policy corpus release, September 2026

Status: release completed September 11. Database publication, the 558-test
regression and public Sai-dev/AWS dev/AWS prod acceptance passed. Application
`7df9a083` is deployed in all three environments. Temporary GPU acceleration
has been removed and the release heartbeat deleted. See
[API acceptance](policy-api-acceptance-2026-09-11.md) for
current verification and source-quality limitations. Dated checkpoints below
preserve the build history and are not the current release status.
Baseline: `main@f34513bd`. Release suffix: `r260908`.

Authoritative manifest: **`manifest-final-v2.json`**, following the reviewed
Florida/Miami scope and crawl-reference corrections. Do not publish from the
previous manifest or previously quoted FL/Miami counts. All 24 changed roots
and candidate SAE backlogs passed the database publication gates.

## Approved scope

Prepare flattened data in Elm `commons` without building retrieval indexes.
Upload validated candidates to the AWS II42 primary, build indexes there,
verify the physical standby, test Commons, and roll out containers. Retain
existing serving tables until the replacement is verified.

- Preserve existing California data and add `sage_us_ca`.
- Merge Washington by stable canonical identity; retain online-only records
  unless deletion is independently established.
- Add complete records from Singapore, the United Kingdom, Florida, Miami,
  Miami-Dade, Kazakhstan, EUR-Lex and UNSC in this release.
- Keep Utah disabled while its text/quality coverage is incomplete.
- Merge valid Kazakhstan records from `sage_kz_full` and `sage_kz`, preferring
  the full source. Do not import incomplete shells or duplicate old snapshots.
- Select one valid language representation per document: English first, then
  the best available original language. Retain language and provenance.
- Include AIFC in the KZ serving corpus while preserving its distinct legal
  regime in document metadata. Do not describe its rules as nationwide law.
- Do not import legacy embedding, ingestion-log, or artifact table trees.

## Publication invariants

Stable public document IDs survive refreshes. All published documents have a
nonempty full text and corresponding nonempty chunks from that same text.
Extraction time is not a publication date or proof of a newer legal version.
Future event/expiry dates must not become publication dates or freshness.
Source slugs remain globally unique. Provenance records every source identity
used for selection and every exclusion reason.

Bulk transport is resumable and checked by table counts and text/chunk hashes.
II42 package, model checkout and numeric contracts must match on both serving
nodes and the temporary runtime. Candidate indexes must be valid, ready and
query-ready before the application registers new corpora. Read-only probes
continue against the current production tables during preparation.

## Temporary GPU acceleration

Host: `huoju@100.89.3.48` (lambda2). Use GPU 0 and GPU 3, each running an
independent II42 document-encoding runtime. These GPUs form one NVLink pair;
no multi-GPU training or PostgreSQL installation is needed. Verify available
memory before launch. Bind runtime listeners to the Tailscale address and
verify the model checkout signature before configuring the database.

Retain the local query runtime lane. Add remote document accelerators only
after a small real encoding/build check. Remove their database configuration
after builds and semantic maintenance converge, then stop these runtimes.

## Data review and corrections

The original source schemas and online tables have not been removed. Elm
release candidates are suffixed `_r260908`; archives live under
`/Volumes/Calf/commons-policy-r260908`. AWS candidates are under the same
suffix, with transport archives under `/data/commons-policy-r260908`.

- Washington: `sage_us_wa` contains 2023 WAC archives. For 46,102 matching
  documents these cannot replace the existing `current_pdf` capture merely
  because extraction happened later. For equal/unknown publication dates,
  the reviewed online representation now wins. Provably newer valid editions
  and English representations still have precedence. A separate corruption
  review found 700 exact-identity readable source alternatives for corrupt
  baseline PDFs; these preserve the public ID and are rechunked. Unreadable
  alternatives are quarantined, not silently accepted. The discarded initial
  selection remains in `_selection_audit` tables. WA's first archive was
  stopped before AWS restore and must not be published.
- California: five whitespace-only shells were quarantined and 88 incorrect
  stored text hashes repaired without changing the source text. Another 133
  existing PDF extractions contained unreadable control/CID glyphs, with no
  same-key/source-URL replacement in the new corpus. They and their chunks
  are excluded from candidates; full records remain in
  `policy_corrupt_docs_ca_r260908`. Generic titles such as `PDF`, `Chinese`
  and `Korean` are not sufficient identity evidence for a replacement.
- Florida: 20 corrupt PDF extractions excluded, no alternate source text.
- Singapore: 30 corrupt PDF extractions excluded, no alternate source text.
- UNSC: meeting `S/PV.4256` has unusable text. A resolution in another
  language is not a translation of that meeting, so that one meeting is
  excluded while valid related resolutions/drafts remain.
- UK: 561 title-only shells excluded. Duplicate texts are collapsed only
  when legal identity and temporal metadata also agree. Earlier overly broad
  Singapore deduplication was rejected because distinct legal metadata would
  have been lost.
- Kazakhstan: full and capped legacy sources are merged by reviewed identity,
  with exact duplicate elimination. AIFC remains in the KZ corpus but retains
  `jurisdiction_code=KZ-AIFC`; English is preferred per document, not required.
- Utah remains disabled: valid-text coverage is incomplete.
- A real Miami-Dade query exposed incorrectly labelled statewide supplementary
  material: 33 Florida SBDC and 47 SelectFlorida pages belong in Florida;
  one reviewed Miami DDA incentive PDF belongs in Miami, not Miami-Dade.
  `policy_release_repair_fl.py` moves these documents and their existing
  chunks together, preserving UUIDs and full source records in an audit table.
  Publisher scope is verified against https://floridasbdc.org/about/ and
  https://selectflorida.org/about/, and the DDA PDF's explicit district terms.
  Transactional write/rollback checks passed on Elm and AWS before application.
  The patch is applied on both: 81 documents / 342 chunks moved, no content
  or UUID change. Three reviewed publisher identities were added. All nine
  candidate chunk triggers remain enabled; document FKs remain validated.
- Florida also contains 593 `discovered_file` records and Miami-Dade one:
  their body is only URL/download-queue metadata, not the fetched file. These
  are not valid full documents. Both nodes now quarantine them while retaining `file_text`
  records and genuine ArcGIS public-register rows. The importer and quality
  audit now reject this explicit source record type; other reviewed corpora
  do not contain it. Full validation and quality checks were rerun successfully
  on Elm; `manifest-final-v2.json` matches the corrected AWS data. The original
  discovery metadata remains in quarantine and original source tables.

The automated corruption audit samples the first and last 4,096 characters
of every selected document (all text for shorter documents). It does not claim
semantic review of every sentence. Separate full-content validation checks
SHA-256, chunk coverage, offsets, ordering, and relationships. Whitespace-only
gaps are accepted only when replaying the splitter reproduces the same chunks.

Quality-cleared and fully validated counts:

| Corpus | Documents | Chunks |
|---|---:|---:|
| California | 1,144,097 | 6,933,232 |
| Washington | 553,554 | 5,398,710 |
| Florida | 2,060 | 69,956 |
| US federal guidance | 92 | 490 |
| Miami | 1,245 | 2,201 |
| Miami-Dade | 194,241 | 194,281 |
| Singapore | 63,493 | 472,878 |
| UK | 2,564,861 | 3,222,174 |
| Kazakhstan/AIFC | 21,680 | 854,280 |
| EAEU | 226 | 3,638 |
| EUR-Lex | 134,656 | 1,107,970 |
| UNSC | 7,764 | 118,929 |

WA retains 453,443 readable previously published IDs and adds 100,111 records.
The 62 previously published IDs excluded for unreadable text remain preserved
in the old serving table and quarantine records; no ID was reassigned to a
different document. Another 66 corrupt new-source records are withheld.

Texas is unchanged. Existing CA/WA bulk exports remain stored in full. The
pre-existing policy Markdown response cap of 400,000 characters remains; it
is not a full-export API for exceptionally large historical raw exports.
In-document chunk retrieval still covers the stored full text.

## Runtime calibration and operational limits

The coordinator is `100.113.213.102`; physical standby is `35.160.175.51`.
Both use the verified II42 0.2.5 package and model checkout signature
`ef701fdf4b8fda87f4d5f5cd89e91d81ab2f67620b9fff7539172d0180326b8f`.
The standalone runtime serves the primary's exact model, not a separately
trained model. GPU 1 and GPU 2 are not used.

The initial batch-16 runtimes on ports 8042/8043 successfully built the small
pilot and multiple candidate indexes. A later batch-64 test on 8044/8045
passed a short-text microbenchmark but failed on long real CA descriptions:
CUDA allocations of 4.3–6.6 GB failed in the decoder, then II42's local
failover tried batch 64 against a local cap of 4. CA CREATE INDEX rolled back;
the candidate tables remained intact.

Increasing the local cap to 16 demonstrated the failure mode's memory cost:
15 CPU workers retained substantially larger ORT arenas. That calibration
was withdrawn. With our candidate builders briefly paused, queued work was
drained and idle runtime workers restarted in two groups, preserving an
available group and all completed response slots. Builders resumed; the
public cutoff endpoint stayed healthy. No PostgreSQL restart was performed.

Current safe configuration: local cap restored to **4**, accelerators on
8042/8043 advertised with **max_batch_size=4, weight=2**. The stopped
batch-64 containers are retained only as debugging evidence. Older in-flight
builders may retain their earlier batch-16 configuration until completion.
Do not enlarge batches or stop 8042/8043 while those builders are active.
The native unequal-batch failover deficiency is an II42 follow-up, not a
Commons query fallback or a reason to alter result semantics.

After every candidate build and semantic backlog converges, remove
`ii42.runtime_accelerators` (restore `[]`), retain local cap 4, drain remote
requests, and stop only the two release runtime containers. Do not remove
the local query runtime.

## Verification and publication procedure

1. Finish representation repair/quarantine on Elm, rerun quality audit and
   full validation. `policy_release_ship.py` requires both clearances.
2. Export source manifest with `policy_release_manifest.py`. It combines
   validation evidence, final counts, and order-independent document/chunk
   fingerprints. SHA-256 archive validation remains the transport check.
3. Apply confirmed quarantine patches to already-shipped candidates using
   exact IDs **and text hashes**, then compare the final manifest on AWS.
4. Prepare PK/unique/FK/B-tree/trigger/ownership relationships. No legacy
   vector columns or TEI service are introduced.
5. `policy_release_publish.py --publish --manifest ...` requires matching
   final data, validated FKs, all 24 changed roots valid/ready/query-ready/
   performance-ready, zero pending SAE work, and standby replay. It atomically
   renames tables/indexes and retains old CA/WA tables. Test the published
   29-root contract on both nodes before exposing new application traffic.
6. Run real REST/MCP tests for every corpus, metadata/Markdown/chunk tests,
   and two-turn A2A search/document-analysis flows for SG, KZ and EU. Then
   commit/push, deploy Sai-dev, validate, and roll out AWS containers.
7. Record final commit, image/deployment identities, public API evidence,
   rollback names/WAL fence, and accelerator cleanup below.

## Pre-publication test evidence

- 404 non-E2E/non-LLM tests passed; 135 intentionally deselected while
  candidate roots are building. This is not a completed release E2E run.
- Web production build passed.
- iOS CoreParserTests passed on the iPhone 17 Pro Max simulator with the
  existing test-target build overrides `GENERATE_INFOPLIST_FILE=YES` and
  `CODE_SIGNING_ALLOWED=NO`.
- A disposable AWS database exercised all ten new table pairs and real II42
  indexes. Insert, source-slug, content-length and update triggers passed.
- Real PostgreSQL atomic rename, FK retargeting, cascade isolation and full
  name rollback passed in the disposable database.
- No-AI business probes passed for FL, US, Miami and EAEU: actual query,
  metadata, full stored text for sampled documents, and in-document chunks.
  These are candidate-level probes, not public deployment evidence.

These earlier candidate checks are superseded by the final 558-test regression
and deployed acceptance linked above. Build progress alone did not establish
application readiness.

## Autonomous continuation

Thread heartbeat `commons` was deleted after release completion on September
11. The following checkpoints preserve its historical work. Do not resume
shipment, candidate builds or publication from these old progress snapshots.

At the last checkpoint:

- 15 candidate roots have been built and are query/performance-ready.
  Florida and Miami now have small pending SAE deltas after the scope patch;
  wait for convergence before publication. CA chunks, UK chunks, WA
  chunks, KZ chunks and SG chunks are still building. CA, WA and UK document
  indexes are ready.
- WA has 553,554 documents / 5,398,710 chunks, zero remaining corruption
  indicators and all full-validation checks zero. Its independent source
  manifest completed; its new shipment/build pipeline has started.
- Source `manifest-without-wa.json` has been generated in the Calf archive
  directory, relayed to `/var/tmp/commons-policy-r260908` locally and `/tmp`
  on AWS. Its FL/US/Miami/EAEU/CA fingerprints match AWS. SG still needs its
  confirmed 30-row quarantine patch applied after its chunk build finishes.
- `manifest-final-v2.json` has completed for all twelve changed corpora and is
  present in the Calf archive directory, the local relay directory and AWS
  `/tmp/manifest-final-v2.json`. FL/Miami/Miami-Dade/US/EAEU/CA/WA/UK/KZ fingerprints
  match AWS. Use this complete manifest for `--publish`; older manifests
  remain solely as evidence of the reviewed previous selections.
- `--prepare` has completed for FL, US, Miami, Miami-Dade and EAEU, including validated
  relationships, ordinary relation indexes, triggers and ownership.
- WA's corrected archive passed transport checksum verification and atomic
  restore. Its complete document/chunk fingerprints match the final manifest
  on AWS; the document index is building (backend 2815735). The stale archive
  was renamed to
  `wa-before-quality-review.dump` on Elm for audit; never publish that archive.
- The existing sequential shipment processes will start UNSC after SG and EU
  after KZ. Do not start duplicate restores while those pipelines are alive.
- Before a complete cutover, run `--prepare` for every candidate corpus,
  compare the complete manifest, and verify all required index states. A
  completed CREATE INDEX alone is not publication approval.

22:27 UTC heartbeat: all five existing builds advanced; 11 roots remain
ready, no new runtime failures, standby streaming with a 1,992-byte transient
lag, approximately 77 GiB memory available and 2.1 TiB disk available. Public
cutoff returned HTTP 200 in 0.288 seconds. No publication or configuration
change was made.

22:42 UTC heartbeat: WA restore and final-manifest verification completed.
Six builds are advancing, including WA; 11 roots remain ready. No additional
runtime failures, standby lag zero, about 76 GiB memory available, public
cutoff HTTP 200 in 0.274 seconds. SG quarantine remains deferred until its
chunk build completes; no serving names or runtime configuration changed.

23:11 UTC checkpoint: Miami-Dade's complete roots and primary business probes
passed, and native document/chunk queries also worked on the physical standby.
The resulting content review found and corrected the scope/crawl-reference
issues above. New scope/detection tests plus existing focused tests: 57 passed.
Corrected FL/Miami/Miami-Dade query/meta/Markdown/chunk probes passed. Explicit
checks confirmed moved IDs are absent in the former corpus and present with
the right jurisdiction in their destination. County permitting guidance is
ranked first for `small business permitting assistance` after cleanup.
Public cutoff remains HTTP 200 (~0.258s), memory available ~77 GiB. No new
runtime failures. No stable tables, deployment or accelerator settings changed.

23:31 UTC heartbeat: WA document index completed and its chunk build started;
13 roots are built. All builders continue to advance, standby lag zero and no
new runtime failures. After the Florida corrections, candidate-only VACUUM /
ANALYZE and native `ii42_index_try_maintain` rotated the small FL/Miami L0s.
Further sealing returns `xid_horizon`: earlier, still-running CREATE INDEX
transactions retain old snapshots (the oldest is SG backend 2500153). This
is a visibility safety boundary, not a failed inference request. Do not spin
on maintenance, stop healthy builds, or relax publication checks. Retry native
maintenance after the older transactions finish and verify convergence then.
The one-hour default low-debt timer and all cluster settings remain unchanged.
Public cutoff returned HTTP 200 in 0.279 seconds.

23:43 UTC heartbeat: UK document index completed and its chunk build started;
14 roots are built. UK and KZ full document/chunk fingerprints match the final
v2 manifest on AWS. Five builds continue advancing. No new runtime failures,
standby lag zero, memory available ~76 GiB, disk available ~2.1 TiB and public
cutoff HTTP 200 in 0.266 seconds. SG's reviewed 30-row quarantine and the
EU/UNSC sequential shipments remain pending. No serving cutover or deployment.

September 9, 00:03 UTC checkpoint: CA document index completed; its chunk
build started. Fifteen candidate roots are built, five chunk builds continue
advancing and the original sequential shipment processes remain alive. No new
runtime failures; standby lag zero, memory available ~76 GiB, disk available
~2.1 TiB. Both release GPU encoders are healthy on GPUs 0/3; other GPU jobs
are untouched. Public cutoff HTTP 200 in 0.296 seconds. Focused catalog,
release selection/quality/scope and II42 schema-contract tests: 42 passed.
Publication, live E2E, deployment and accelerator removal remain pending.

00:13 UTC heartbeat: all five chunk builds advanced; fifteen roots remain
built, standby replay lag zero, runtime failure counters unchanged. No
publication or configuration change; healthy builders remain untouched.

00:28 UTC heartbeat: five chunk builds still advance; fifteen built roots,
standby lag zero and no additional runtime failures. SG correction and
EU/UNSC shipment remain gated by their existing sequential builds. No
cutover, redeployment, retry loop or runtime configuration changes.

00:43 UTC heartbeat: all five active chunk builds advanced again; fifteen
roots remain built. Replication lag is zero and all runtime failure counters
are unchanged. No release actions became eligible during this interval.

00:59 UTC review: recent block-progress slopes suggest some large chunk
builds could exceed a day; block progress is not a linear whole-build ETA.
The builder's previous session-level 24-hour statement timeout would roll
back a still-healthy CREATE INDEX. Future build connections now set
`statement_timeout=0`, retain `lock_timeout=5s`, and remain monitored. No
API/global timeout is changed. Updating this script does not change the five
already-running backend sessions: their original 24-hour timers remain a
known risk requiring review before expiry, not a solved issue. Do not cancel
or restart them merely to load the script change. SG's current statement
started about September 8 20:38 UTC, KZ 21:08, UK 23:34, WA 23:22 and CA
September 9 00:00; verify live query ages before acting on these approximate
times. All five advance, fifteen roots remain built, replication lag zero
and runtime failure counters unchanged.

The no-deadline builder script is installed at the existing AWS pipeline
entrypoint `/tmp/commons_policy_release_build_20260908.py`, so future EU/UNSC
connections will use it; existing Python/build processes remain untouched.
The active `ii42.runtime_document_pipeline_depth` is already 4096. Increasing
that setting is not a justified throughput fix; the native effective depth
is additionally constrained by available execution lanes. No pipeline,
accelerator-window or runtime-worker setting was changed in this review.

At 01:59 UTC GPU0 recorded one HTTP 400 `empty request`; the server emits
this when socket receive
ends/fails before a complete header, not for CUDA/model failure. Native
recovery succeeded: subsequent requests complete, consecutive failures zero,
no backoff and no failed build. Both encoder containers are healthy. A stuck
read-only Docker-log SSH diagnostic was stopped; no runtime was restarted.

At 06:09 UTC GPU3 had recorded one HTTP 400 `empty request`, matching the
earlier GPU0 socket-read symptom. Subsequent successes advanced with zero
consecutive failures and no backoff; global failed tasks stayed at two.

06:41 UTC milestone: SG's chunk root completed, making 16 built roots.
Both SG roots are query/performance ready. Applied the reviewed SG quarantine:
30 documents and 1,589 chunks removed from candidates, rejected documents
preserved. Prepared SG relationships and verified final-v2 fingerprints.
Real SG query/meta/Markdown/document-chunk probe passed (3.456 seconds).
UNSC was already restored by the shipment pipeline; its final-v2 fingerprint
also passed. No shipment/build process or UNSC backend remained, and neither
UNSC II42 root existed. Prepared its relationships and explicitly resumed
only its index builder; did not repeat import. New builder uses no statement
deadline. Public tables and application deployment remain unchanged.

At 07:14 UTC GPU3's HTTP 400 `empty request` counter increased to two;
follow-up showed advancing successes, consecutive failures zero and no backoff.

07:54 UTC milestone: UNSC chunk root completed; 18 candidate roots built.
Both UNSC roots are query/performance ready with no SAE backlog. Actual
query/meta/Markdown/in-document chunk probe passed in 3.491 seconds.

At 07:54 UTC GPU3 had three HTTP 400 `empty request` failures and two
connection failures; follow-up successes advanced, consecutive failures
zero and no backoff. Global failed tasks stayed at two.

At 13:08 UTC GPU3 recorded a fourth HTTP 400 `empty request`; subsequent
successes advanced with zero consecutive failures and no backoff.

At 14:43 UTC GPU0 had recorded its third HTTP 400 `empty request`;
follow-up successes advanced with zero consecutive failures and no backoff.

15:46 UTC milestone: UK chunk root completed, making 19 built roots.
Both UK roots are query/performance ready with zero pending SAE. Prepared
relationships/ownership, verified final-v2 data fingerprints, and passed
actual query/meta/Markdown/in-document chunk probe in 1.476 seconds.
No serving cutover or deployment.

At 15:46 UTC GPU0 had four HTTP 400 `empty request` failures; GPU3's
connection failures increased to three. Both continued succeeding with zero
consecutive failures and no backoff. Global failed tasks stayed at two.

21:12 UTC failure/recovery: PostgreSQL log confirms at 21:08:20.850 UTC
PID 2583332 failed with `canceling statement due to statement timeout`.
KZ chunk root rolled back; its completed document root and source data remain.
Verified no KZ build/backend or shipment process remained before resuming
only KZ's builder with statement_timeout=0, under remote nohup. Log:
`/data/commons-policy-r260908/kz-build-retry-20260909.log`.
This rebuild restarts the chunk scan; no resumable completed index exists.
CA and WA were not interrupted. Their original 24-hour deadlines remain.
The previous local shipment pipeline was gone and EU had no destination
table, so started EU shipment alone with the existing validated shipping
script. Initial local nohup did not persist (empty log and no process), so
relaunched in tracked exec session 68659 and verified the process separately.
It will build with no statement deadline. No duplicated restore/build.

EU shipment completed: 134,656 documents and 1,107,970 chunks; archive SHA256
`34c740df539fc654e94a6a8df303c57f331ea87037007e99e93dceba1a06a6c2`.
Final-v2 fingerprints verified on AWS. Its document index is building.

23:29 UTC failure/recovery: PostgreSQL confirms WA PID 2815735 failed at
23:22:18 UTC with statement timeout. Its chunk root rolled back; document
root and source data remain. Verified no WA builder/backend remained, then
resumed only the fixed no-deadline builder under remote nohup, logging to
`/data/commons-policy-r260908/wa-build-retry-20260909.log`. No reimport.

Latest status at 23:45 UTC: 19 completed roots, replica lag zero, failed
tasks stable at five. KZ scan 44,476/163,976 (2h32m);
EU doc 21,827/26,624; CA 783,413/1,333,824 (23h46m).
WA retry PID 4151738 advances at 13,767/1,050,888 (16m).
CA still has its original 24-hour timer. GPU3 connection failures reached
four; subsequent successes advance, consecutive failures zero, no backoff.
FL/Miami small SAE backlogs still pending. No public cutover or deployment.

September 10 00:01 UTC: CA original PID 2684784 timed out at September 9
23:59:07.189 UTC. Confirmed no CA builder/backend and no completed chunk
root; resumed only the fixed builder, Python PID 4172569, log
`/data/commons-policy-r260908/ca-build-retry-20260910.log`. Existing document
root is ready. All remaining builders now use no statement deadline.

New production concern: live PostgreSQL logs repeatedly reject PubMed
`UPDATE ... updated_at` and maintenance CTE writes with `ii42 active L0 hard
frontier is exhausted while pending L0 is unsealed`. This affects the serving
table, not just candidates. PubMed root remains query_ready; active L0 is
1024 pages, pending L0 512 pages, semantic pending 10,761. Last recorded
semantic completion is about 28 hours old. Oldest backend_xmin holders are
II42 runtime service PIDs 2681298 onward, age 26 hours, xmin 11550271;
therefore candidate builders alone are not sufficient to explain the horizon.
A single bounded native try_maintain returned lock_busy. No engine binary,
global maintenance settings or active runtimes changed. Requires engine
maintenance/horizon investigation; do not treat writes as healthy.

00:18 UTC milestone: EU document root completed and query_ready is true;
20/24 candidate roots now exist. No EU builder/backend remained and chunk
root was absent; no backend error for PID 4066218 was found. Resumed only
EU builder through remote nohup (not shipment), logging to
`/data/commons-policy-r260908/eu-build-resume-20260910.log`; output confirms
existing document root ready and chunk build started. The prior orchestration
exit cause remains unconfirmed. CA retry 5,937/1,333,824, KZ 56,944/163,976,
WA retry 33,912/1,050,888. Replica lag zero, runtime failures stable at 11.
FL/Miami pending SAE is 80/340 and 1/2 respectively. PubMed hard-frontier
write errors persist in fresh 00:18 logs; no serving cutover or deployment.

Historical checkpoint, September 11 03:22 UTC: the database cutover
has committed atomically after all 24 candidate roots, final fingerprints,
four validated FKs per corpus and standby replay passed. Previous CA/WA
tables are retained. The 29-root application contract passes on both read
nodes. All 550 application tests passed; no commit, push, container
rollout or GPU-runtime cleanup has occurred yet. The build-status script
selects candidate names, so zero candidate roots after this rename is
expected; use application readiness/stable names for subsequent checks.
At 22:01 GPU3's HTTP 400 empty-request count increased from four to five;
subsequent successes advanced, with no consecutive failure or backoff.
The WA retry has advanced beyond 24 hours without the original statement
timeout, consistent with the corrected builder's unlimited statement deadline.
The 22:17 resource check found 2.0 TiB space and 64 GiB available RAM, with
7.1 GiB swap used. PubMed writes resumed after the 14:15 native seal but
its headroom was exhausted again by 17:05; fresh hard-frontier write
errors are confirmed. The next pending frontier reports xid_horizon.
See the 14:31 and 17:05 checkpoints below.

Updated ETA at 19:52 UTC: CA is at 68.4% and WA at 74.9% of reported
blocks. Since 15:58 UTC their rates are approximately 59,263 and 53,112
blocks/hour, projecting another 7.1 and 5.0 scan hours, respectively.
Whole-run rates project 9.2 and 6.8 hours. Allow approximately 8-12 hours
for the remaining parallel index builds including finishing work, subject
to text variability and later build phases. This excludes final validation,
maintenance recovery, cutover and deployment; those gates remain open.

Earlier ETA at 15:58 UTC: CA 681,703/1,333,824 (51.1%), WA
580,138/1,050,888 (55.2%). The preceding four-hour rates were approximately
56,958 and 44,039 blocks/hour, projecting 11.4 and 10.7 more scan hours.
Whole-run rates instead project 15.3 and 13.4 hours. Allow 16-24 hours for
parallel builds and finishing work, then 4-8 hours for release validation
and deployment, conditional on maintenance and release gates passing.

ETA snapshot at 11:50 UTC: CA 445,786/1,333,824 (33.4%), WA
397,729/1,050,888 (37.8%). Since 00:18 UTC, their measured scan rates
are approximately 38,137 and 31,545 blocks/hour, projecting 23.3 and
20.7 more hours respectively if those rates hold. The most recent
19-minute slopes instead project 13.5 and 23.7 hours, demonstrating
uneven progress. Budget 24-36 hours for the remaining parallel builds,
including finishing work, followed by an estimated 4-8 hours for final
validation/cutover/deployment if release gates pass. Scan percentages
are not end-to-end completion percentages. PubMed still has 15,441
reported pending semantic items, no new completion for about 39.9 hours,
and fresh hard-frontier write errors at 11:50 UTC. That unresolved
maintenance issue makes the final deployment estimate conditional.
KZ and EU completed. Roots now 22, replication lag zero, runtime failures 11,
GPU0/GPU3 connection failures reached three/six, with successes, no backoff
and zero consecutive failures. The 00:34 activity inspection showed 15
runtime service processes holding xmin 11550271 for 26h38m, one runtime
process without xmin, and an active maintenance worker with the same xmin.
pg_blocking_pids is empty for these processes: not an ordinary heavyweight
lock blocker chain. No runtime cancellation or engine modification performed.

06:02 UTC diagnostic correction: do not infer a 32-hour pinned snapshot
solely from runtime xact_start in pg_stat_activity. Runtime per-worker
request IDs/success counters keep advancing, and the idle query worker has
no xmin. XID 11550271 belongs to the active KZ candidate build. Ordering
by actual xmin age, rather than xact_start, shows KZ build xmin 10590298 and
WA build xmin 10617479 are older than the runtime-reported xmin 11550271.
The long candidate transactions therefore remain real horizon holders;
earlier wording must not be read as proof of a runtime snapshot leak.
PubMed semantic pending increased to 15,441 with no new completion telemetry
(about 34 hours old). One bounded native maintenance attempt timed out after
20 seconds; no further retry loop, runtime stop, or engine changes. Exact
PubMed seal blockage still needs engine-level evidence before remediation.

07:37 UTC milestone: KZ document and chunk roots are complete with zero SAE
backlog. Prepared relationships/ownership, verified final-v2 data fingerprints,
and passed real no-AI query/meta/Markdown/in-document chunk probe (1.427s),
sample `Policy:KZ:d1ed29c0-d1fa-58ab-b452-4efb1a6e3d51`. No serving cutover.

07:54 UTC milestone: EU document and chunk roots complete with zero SAE
backlog. Prepared relationships/ownership, verified final-v2 data fingerprints,
and passed real no-AI query/meta/Markdown/in-document chunk probe (3.073s),
sample `Policy:EU:6fb3314d-5f1b-4c5e-be41-c0b4bbaab45e`. Only CA/WA chunk
builds remain, plus final maintenance/verification and deployment gates.

12:07 UTC maintenance investigation: WA is now the oldest observed xmin
holder (PID 4151738, xmin 10617479), followed by CA (PID 4172572,
xmin 11550271). Runtime workers have advanced to xmin 11654095; the
physical replication slot has no xmin/catalog_xmin. This further weakens
the earlier runtime-leak hypothesis. Current local II42 source audits all
pending L0 record XIDs against GetOldestNonRemovableTransactionId of the
heap and returns xid_horizon when any record is not old enough. That
mechanism is consistent with cross-table build snapshots delaying PubMed
sealing, but a completed live PubMed maintenance result is still needed
to identify its exact seal reason; prior probes timed out or found the
maintenance lock busy. Source inspection alone is not proof of the exact
deployed execution path. No new maintenance retry, engine edit or active
build/runtime interruption was performed.

12:44 UTC diagnostic update: a bounded PubMed native maintenance probe
used 24 CPU seconds in 25 seconds of elapsed time, with no heavyweight
lock blocker, then hit its explicit 45-second diagnostic timeout. A second
15-second invocation sampled only its own diagnostic backend: the deployed
stack was in term-COW checksum/deserialization during compaction fold
preflight, called from the pending-seal compaction-required branch. Thus
old build snapshots alone are not an established explanation or remedy
for PubMed's stalled maintenance. Exact seal reason and autonomous worker
behavior still need diagnosis. See
[the maintenance evidence](policy-release-pubmed-maintenance-2026-09.md).
No serving backend, builder or runtime was stopped or debug-attached;
root generation and pending counts remained unchanged after the probes.

13:54 UTC: the deployed binary's seal_reason was captured from a separate
bounded diagnostic backend and is exactly term_extent_limit. It enters
native compaction to make pending sealing possible; this is more precise
than the previous snapshot-horizon hypothesis. After the short diagnostic
timed out, its backend was confirmed gone and the root stayed unchanged.
One native maintenance operation with a five-minute statement deadline
was then started to distinguish expensive-but-finite compaction from
failure to converge. Inspect
`/tmp/commons-pubmed-maintenance-bounded-20260910.log` and application_name
`commons-pubmed-bounded-maintenance` before acting; never duplicate it.
The initial log redirection under /data failed before psql started; the
verified launch uses /tmp. No engine parameters or binary were changed.

14:12 UTC maintenance milestone: the five-minute native operation completed
at 14:00:50 UTC after 265.46 seconds, maintained=true, reason=extent_pressure,
mode=segment_compaction. It merged two segments (31,147,196 input bytes),
reused 37,921 blocks and advanced PubMed generation 73570 to 73572;
sealed segment count fell from 69 to 68. This proves that the sampled
compaction is expensive but finite, rather than an established deadlock.
Semantic pending is still 15,441, so recovery is not complete. After
confirming the prior backend exited, started one five-minute follow-up
native action to attempt the next maintenance step. Its application_name
is commons-pubmed-followup-maintenance and log is
`/tmp/commons-pubmed-maintenance-followup-20260910.log`. Do not duplicate it.

14:31 UTC recovery milestone: follow-up maintenance sealed pending L0 at
14:15:13 UTC, taking 102.88 seconds, advancing generation to 73573.
The last observed hard-frontier error was 14:15:11 UTC. A direct indexed
read now sees committed PubMed updates through 14:31:35 UTC, including
PMCID:PMC10389428 and PMCID:PMC5740065. Writes have resumed in this window;
semantic completion has not yet resumed and this is not full convergence.
The new active L0 had 677 records/107 pages at 14:30 UTC, while the prior
active frontier became pending (6,723 records/1,024 pages). After confirming
no previous native operation remained, launched one further five-minute
action, application_name commons-pubmed-followup2-maintenance. It completed
in 44 milliseconds with maintained=false, reason=xid_horizon. No operation
remains active. Log: `/tmp/commons-pubmed-maintenance-followup2-20260910.log`.
The next pending segment is now blocked by the snapshot horizon rather
than term extents; do not repeatedly invoke maintenance until that horizon
changes. Restored write headroom is finite and may fill before CA/WA finish.

14:49 UTC serving-root check found all nine current serving roots
query_ready, with zero L0/semantic backlog on the six policy roots and
sys_chunks. Latest arXiv/PubMed check at 16:48 UTC: committed PubMed
updates continue through 16:48:31 UTC; its active/pending L0 pages are
988/1,024 and semantic pending is 21,839. arXiv active/pending pages are
693/512 and semantic pending is 9,107. WA/CA still hold xmin 10617479 and
11550271 respectively. No extra maintenance was invoked; continue
monitoring write headroom while the old build snapshots remain.
The log inspected at 16:48 still ends its hard-frontier errors at 14:15:11 UTC.
A read-only diagnostic at 16:15:34 used an incorrect arXiv index name and
aborted its own transaction; retrying through the catalog succeeded. Those
three diagnostic errors are not serving-request failures.

At 16:48, PubMed active L0 has only 36 pages left before its observed
1,024-page hard frontier. The last 16 minutes added 91 pages, suggesting
approximately six more minutes of headroom if that rate holds. This is
an imminent recurrence risk, not evidence that writes have already failed
again. The pending frontier remains blocked by the unchanged build horizon;
do not retry identical maintenance, weaken visibility, or interrupt healthy
builders without an explicitly reviewed alternative.

17:05 UTC confirmed recurrence: PubMed active and pending L0 are both
1,024 pages; semantic pending is 22,086. The latest visible updated_at is
16:55:13.862 UTC (PMC11343219), while fresh serving-role hard-frontier
errors recur through 17:05:02 UTC. Both build snapshots are unchanged
(WA xmin 10617479, CA xmin 11550271). arXiv reports active/pending
694/512 pages and 9,122 semantic pending. Both serving roots still report
query_ready; that is not evidence of successful writes or a tested HTTP
search path. The earlier native maintenance created a finite successful
write window, not a permanent fix. No identical maintenance retry, engine
change, build interruption or release cutover was performed. This remains
an open production-write and publication gate; preserve the evidence for
II42-level resolution rather than mask the failure in Commons.

23:55 UTC follow-up: PubMed remains at active/pending 1,024/1,024 pages,
semantic pending 22,086, and last committed updated_at 16:55:13.862 UTC.
Hard-frontier errors continue in the 23:55 log and both build snapshots
are unchanged. This is the same previously reported failure, with no new
failure mode or native maintenance action. Candidate builders and replica
replay remain healthy; no release gate has been bypassed. arXiv active
L0 is 724 pages, pending L0 512 pages, and semantic pending 9,382.
The 23:54 replica sample had 520 bytes of lag; the 23:55 follow-up was zero.

September 11, 01:45 UTC WA milestone: both roots are query/performance
ready with zero semantic backlog. Prepared the candidate relationships,
triggers and ownership, reverified final-v2 fingerprints, and passed the
real no-AI query/meta/Markdown/in-document chunk probe in 3.338 seconds.
Sample: `Policy:US-WA:a39eedcc-1340-4317-8ef9-20b19d33d558`.
Only the CA chunk root remains to build. The 01:27 scan-based estimate
was another 1-2 hours including finishing work; publication/deployment
still require their separate gates.

With WA's snapshot gone, CA PID 4172572 is the oldest observed holder,
xmin 11550271; runtime workers have advanced to xmin 11675980. One
bounded native action per serving root, after confirming no prior action
remained, returned xid_horizon: PubMed at 01:44:54 (50 ms), arXiv at
01:45:40 (22 ms). No identical retries while CA retains this horizon.
PubMed still has fresh hard-frontier write errors; its latest visible
updated_at is September 11 00:00:03.674, so the previous September 10
16:55 value is no longer the latest. This isolated newer write is not
recovery. At 01:44 arXiv active/pending L0 is 1,024/512 pages and
semantic pending 11,594; its latest updated_at is 01:32:30.101.
PubMed remains at 1,024/1,024 pages and semantic pending 22,087.

At 01:46, bounded native maintenance returned xid_horizon for FL docs.
FL chunks and both Miami roots first rotated active L0 successfully;
one subsequent action per changed root then returned xid_horizon.
Thus all four small candidate backlogs now have explicit pending-seal
horizon evidence. No maintenance operation remains active. Wait for
CA completion before the next convergence step; no engine configuration,
visibility rules, healthy builder or runtime was changed.

September 11, 02:58 UTC CA milestone: the final-v2 fingerprint passed,
and real query/meta/Markdown/in-document chunk probing passed in 2.773s,
sample `Policy:US-CA:cdd8bba2-686b-52c0-a65f-4bc0fbede1e6`.
CA relationship preparation has not committed yet: two attempts rolled
back at the five-second lock deadline while changing chunk-table ownership.
The blocker is not the heap lock: native maintenance PID 1308883 holds
AccessShareLock on the new chunk index, OID 66432926, while preparing/
publishing its semantic query accelerator. Do not retry merely because
the heap has no locks. At 02:58 the worker is active and progressing;
wait until its index lock is released before rerunning --prepare ca.
All other eleven changed corpora have their four FKs validated.

After CA's build snapshot ended, FL/Miami backlogs converged automatically,
and serving arXiv/PubMed writes and semantic completion resumed without
another manual maintenance call. The newest inspected hard-frontier error
is 02:45:20.323. PubMed updated_at advanced from 02:55:30 to 02:58:01;
arXiv's latest sampled update is 02:54:27. At 02:58 active/pending pages
are arXiv 162/0 and PubMed 83/512. Semantic telemetry has recent successful
batches, though total pending work is not yet zero. Verify sustained
recovery over subsequent windows before declaring this issue resolved.
Two later errors concern the existing PubMed DOI unique constraint
(02:49 and 02:51), separate from the II42 frontier error. The 02:55 and
02:57 lock-timeout errors belong to our rolled-back candidate preparation.

## Database publication, September 11

At 03:16 the native CA index maintenance lock was gone. CA preparation
then committed successfully. A serving-role arXiv UPDATE probe succeeded
and was rolled back; PubMed committed writes continued through 03:16:06,
providing a longer recovery window without further native intervention.

The publication script reverified all twelve fingerprints and every
readiness/FK/replication gate, then committed 82 audited renames atomically.
Log: `/data/commons-policy-r260908/publish-20260911.log`.
WAL fence: `36A/60C38AE0`. Rollback audit:
`commons.policy_release_renames_r260908`. Former serving tables retained at
that publication checkpoint:

- `commons.data_policy_ca_previous_r260908`
- `commons.data_policy_ca_chunks_previous_r260908`
- `commons.data_policy_wa_previous_r260908`
- `commons.data_policy_wa_chunks_previous_r260908`

These four tables were subsequently backed up and retired at **September 11,
05:42:40 UTC**, after the new deployment passed acceptance. Current tables and
shared dimensions remain intact; rename-only rollback is no longer available.
See [the language-release and retirement report](policy-language-and-retirement-2026-09-11.md)
for the exact scope, verified Elm archive and post-deletion checks.

The first application gate exposed a pre-existing comparison bug:
pg_class.reloptions preserved the build SQL spelling `0.50`, whereas the
startup contract compared it as a string against `0.5`. The numeric
configuration is identical. Fixed `api/lifecycle.py` to compare this
numeric option using Decimal, retaining strict rejection of wrong/missing
values. Thirteen lifecycle tests pass, including numeric spelling and
wrong-value regression cases. No index setting or engine binary changed.
The corrected application gate and API schema verification pass for all
29 expected roots on both nodes.

Full pytest uses primary plus standby read routing. Its first run passed
187 tests and stopped on three test-only KeyErrors in the new SG/KZ/EU
two-turn scenarios: the assertion incorrectly expected `identifier` for
the chunk tool, whose actual parameter is `document_id`. Corrected the
assertions without changing either tool's interface. All three scenarios
now pass in the continuation run. The collected suite has 550 tests;
the continuation runs the 363 failed or previously unexecuted tests,
without repeating the 187 unaffected passing tests.

The continuation completed at 03:47:15 UTC: **363 passed in 202.92s**.
Together with the first run's 187 unaffected passing tests, all **550**
collected tests passed. This includes all thirteen corpora's real
REST/MCP/document/chunk coverage, SG/KZ/EU two-turn live A2A, existing
arXiv/PubMed APIs, concurrent service tests and worker regressions.

Initial log: `/tmp/commons-release-full-suite-20260911.log`; result:
`/tmp/commons-release-full-suite-20260911.result.json`. Continuation runner
PID 66191; log `/tmp/commons-release-remaining-suite-20260911.log`; result
`/tmp/commons-release-remaining-suite-20260911.result.json`. The local standby
SSH tunnel uses port 49822, control socket
`/tmp/commons-r260908-standby.sock`, with parameters recorded in
`/tmp/commons-r260908-standby-tunnel.json`. Retain until tests finish.
Do not duplicate the test run if its tool session is gone. Test logs may
contain authenticated example commands; inspect summaries without exposing
credentials. At 03:24 both public /api/auth/me endpoints returned their
expected anonymous 401 in under 0.4 seconds. Containers still run the
previous application release; deploy the numeric-readiness fix with the
new corpus code after the release tests pass.

Deployment access verified: GitHub main remains at the local baseline,
and authenticated ArgoCD API access works for both AWS environments. The
application is `ii-commons-aws` in each server, namespace `commons`, with
all existing API/hamster/frontend pods healthy at image SHA
`791427031617f109ff77bc4d861091e154e90e4b`. Local kubectl credentials are
not authorized by EKS; no cluster permissions were modified. Private
ArgoCD session state for this release is stored in the mode-0600 file
`/tmp/commons-release-argocd-auth-20260911.json`; never print its tokens.
AWS dev also has an existing TEI deployment. This release has not changed
that separate configuration; the new Commons code does not require it.

## Final application acceptance and rollout

Application commits `d5f1ee70`, `065eb2a1` and `7df9a083` were pushed to main.
The final complete suite passed **558 tests**, superseding the earlier split
550-test run. Real public acceptance passed on Sai-dev, followed by **60/60
checks on AWS dev** and **60/60 on AWS prod**. The production run finished at
04:49:21 UTC. Every registered corpus was exercised through REST, MCP and
natural-language A2A, including document metadata/Markdown, follow-up chunks,
full-text placeholders and citation IDs. Refine/rerank and multilingual KZ
queries also passed.

All environments run application image/commit
`7df9a083e5385b888a69b820ebccca98f1079ac7`. AWS dev and prod Argo applications
are Synced/Healthy. Production's two API, two frontend and three hamster pods
were all verified on the new image. Configuration was preserved, including
both database nodes for the AWS APIs and primary-only writes/coordination.
Workers continue progressing independently; OAI reported no pending dates
through September 10. Public document pages, sitemaps, arXiv/PubMed queries
and the persisted two-turn SG session were also checked.

Temporary GPU accelerators were removed from the primary configuration,
only our GPU 0/3 runtime containers were stopped, and the test standby SSH
tunnel was closed. Rollback tables, source archives and the atomic rename
audit remain intact. The release heartbeat has been deleted.

See [the acceptance report](policy-api-acceptance-2026-09-11.md) for exact
workflow/image evidence, timings, fixes and remaining source-quality issues.
Final documentation/test-script commits do not change the deployed runtime
files and do not require rebuilding the validated images.
