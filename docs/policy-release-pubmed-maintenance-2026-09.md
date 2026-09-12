# PubMed maintenance investigation during policy release

Status: writes recovered after the final candidate build ended; automatic
maintenance remains under observation. Evidence starts September 10, 2026,
at 12:40 UTC. No engine changes or active build/runtime interruption.
The policy-table cutover occurred September 11 after its release gates passed.

## Observed production behavior

The serving PubMed root
`commons.data_pubmed__title_abstract__field_aware_bm25_idx` remains query-ready,
but writes repeatedly fail with:

```text
ii42 active L0 hard frontier is exhausted while pending L0 is unsealed
```

The root reports generation `57037179/1/73570`, 69 sealed segments,
pending segment 73568, and 15,441 pending semantic items. Active and pending
L0 each have 1,024 pages. Semantic completion has not advanced for about
40 hours. Readiness is not evidence of write or maintenance health.

## Live native maintenance evidence

A diagnostic connection ran this native operation with `lock_timeout=1s`
and `statement_timeout=45s`:

```sql
SELECT public.ii42_index_try_maintain(
    'commons.data_pubmed__title_abstract__field_aware_bm25_idx'::regclass
);
```

It reached its explicit 45-second diagnostic timeout. After 25 seconds,
its backend PID 563394 had consumed 24 CPU seconds, used approximately
2.12 GiB RSS, and read about 33 MiB from storage. `pg_blocking_pids` was
empty and no wait event was reported. This probe was CPU-bound at the
observed point, rather than waiting for a heavyweight PostgreSQL lock.

A separate 15-second diagnostic invocation was used solely to capture a
stack from its own backend PID 564652. GDB detached immediately after the
backtrace; no serving request backend, builder or runtime worker was attached.
The stack from the deployed binary was:

```text
ii42_checksum_update                         ii42_segments.c:239
ii42_segment_blob_checksum                   ii42_segments.c:251
ii42_term_cow_object_deserialize              ii42_term_cow.c:5400
ii42_segment_pages_load_term_cow_object       ii42_segment_pages.c:3398
ii42_term_cow_patch_load_leaf                 ii42_term_cow.c:3407
ii42_term_cow_replace_fold_preflight_external ii42_term_cow.c:4278
ii42_segment_pages_cow_replace_fold_safe      ii42_segment_pages.c:9675
ii42_am_segment_compaction_refine_for_folds   ii42_am.c:17254
ii42_am_try_compact_segments                 ii42_am.c:19536
ii42_am_try_maintain_index_oid                ii42_am.c:42694
```

The sampled caller corresponds to pending sealing requiring compaction.
The exact `seal_reason` was not captured; do not claim a particular extent
or segment limit from this sample alone. The second probe also reached its
explicit diagnostic timeout. Root generation and pending counts were
unchanged afterward.

## Interpretation and limits

CA/WA builds do hold old database snapshots. However, the sampled PubMed
maintenance invocation reached the compaction/fold-preflight path, rather
than returning `xid_horizon`. Waiting for candidate snapshots to finish is
therefore not yet an adequate explanation or a demonstrated remedy for
PubMed's stalled maintenance.

The 45-second threshold belongs to our diagnostic connection; it is not
evidence that the autonomous maintenance worker has the same timeout.
One stack sample identifies executed work, not an infinite loop or its full
cost. We still need the exact compaction trigger and evidence of why normal
background maintenance does not complete this work. Preserve the current
binary and healthy candidate builds while investigating. Do not work around
the engine by weakening visibility, write, or release-readiness contracts.

## Background scheduler observations at 13:01-13:03 UTC

The extension catalog and installed default version both report 0.2.5.
Server default statement_timeout and lock_timeout are zero; the diagnostic
timeouts above were connection-local. PostgreSQL permits 48 background
workers, and the observed backend inventory does not exhaust that allowance.

Native runtime-state telemetry reports eight pending maintenance hints and
zero hint overflows. Maintenance catalog reconciliation last examined 33
roots, while its recorded service count remained 2,575 across the sampled
interval. The last served OID is the PubMed root, 57037179. Hint sequence
and maintenance-cycle timestamps advance. No active maintenance worker,
pending launch, or stale active-worker count was present in the snapshots.
A separate pg_locks snapshot found no advisory lock or PubMed-index
relation lock at that instant. These instantaneous observations do not
exclude short-lived workers or transient contention; they do not establish
that the scheduler is stopped. No further maintenance invocation or
configuration change was made during this interval.

At 13:20 UTC, the supervisor's mapped ii42.so inode matched the installed
library (393501), with no deleted mapping. The library modification time
was September 3 05:46 UTC, before PostgreSQL started at 05:52 UTC that day.
This provides no evidence of a replaced-but-still-mapped engine binary as
the explanation for the scheduler/manual-maintenance difference.

## Exact seal reason and bounded convergence check

At approximately 13:54 UTC, an additional diagnostic backend (PID 624249)
was sampled at the entry to ii42_am_try_compact_segments. Its caller's
seal_reason was exactly `term_extent_limit`; seal_outcome was optimized out.
The debugger detached immediately. The connection used a 20-second
statement deadline, timed out, and exited. Root generation 73570 and the
15,441 semantic-pending count remained unchanged afterward. No serving
request, runtime or candidate builder was attached.

A single native maintenance invocation was then launched with a five-minute
statement deadline and one-second lock deadline. Its purpose is to allow
the observed compaction path more than the earlier diagnostic deadlines,
without assuming those artificial timeouts prove an engine deadlock. It
does not change the engine's configured memory budget or any global setting.
Check its log at `/tmp/commons-pubmed-maintenance-bounded-20260910.log` and
its application_name `commons-pubmed-bounded-maintenance` before any further
maintenance action. Do not start another invocation while it is active.
An initial attempt to redirect its log under /data was denied before the
database command started; only the subsequent /tmp launch runs the operation.

## First native compaction completed

The bounded invocation started at 13:56:24.947 UTC and finished at
14:00:50.411 UTC, taking 265.46 seconds. It returned:

```text
maintained=true, reason=extent_pressure, mode=segment_compaction,
pending_blocked=true, first_segment=67, segment_count=2,
input_bytes=31147196, reused_blocks=37921, reclaimed_documents=0
```

At 14:12 UTC, generation had advanced from 73570 to 73572, with 68 sealed
segments instead of 69. Semantic pending remained 15,441. The original
45-second probes were too short for this particular native operation;
they must not be presented as proof that the engine cannot converge.
The unexplained autonomous-maintenance behavior and write recovery remain
open. A single subsequent native action, again limited to five minutes,
was started only after the first backend was confirmed gone. Its log is
`/tmp/commons-pubmed-maintenance-followup-20260910.log`, and application_name
is `commons-pubmed-followup-maintenance`. No engine setting or binary changed.

## Pending frontier sealed and writes resumed

The follow-up completed at 14:15:13.415 UTC, after 102.88 seconds, with
`maintained=true, reason=pending_l0_sealed, mode=segment_seal` and 3,052
reused blocks. Generation advanced to 73573. The last hard-frontier error
in the inspected log was at 14:15:11.667 UTC, immediately before sealing.

At 14:31:35 UTC, an indexed read from another connection observed committed
PubMed updated_at values of 14:31:35.535 and 14:31:35.479 for PMC10389428
and PMC5740065. This establishes resumed writes in that window. At 14:30,
the new active frontier had 677 records/107 pages, and the formerly full
active frontier was now pending with 6,723 records/1,024 pages. Semantic
pending was 16,118 and completion telemetry remained unchanged, so write
headroom has been restored but automatic convergence is not yet proven.

One further five-minute-bounded native action was launched after verifying
the previous backend was gone. It completed at 14:31:36.541 UTC in 44 ms:

```text
maintained=false, reason=xid_horizon, mode=segment_seal,
compaction_required=false, reused_blocks=0
```

Its application_name was `commons-pubmed-followup2-maintenance`; no backend
remains active. Log: `/tmp/commons-pubmed-maintenance-followup2-20260910.log`.
This distinguishes two successive barriers: term extent pressure on the
old pending segment was cleared through native compaction and sealing;
the next pending segment cannot yet cross the snapshot horizon. Do not
repeat maintenance while the horizon is unchanged. The new write headroom
is finite and may fill again before the large candidate builds finish.
Full automatic-maintenance and write recovery therefore remain open gates.

## Write frontier exhausted again

At 17:05 UTC, active and pending L0 both report 1,024 pages, with 22,086
semantic items pending. The latest committed updated_at observed through
the ordinary B-tree is 16:55:13.862 UTC (PMC11343219). Fresh serving-role
errors with the same hard-frontier message recur through 17:05:02 UTC.
WA and CA still hold xmin 10617479 and 11550271, respectively; neither
builder has stopped, and both continue making block progress.

This confirms that the 14:15 seal provided a temporary write window, then
the next pending frontier and unchanged horizon became the limiting case.
No repeated native maintenance was invoked after its explicit xid_horizon
result. No visibility rule, binary, serving schema, or healthy builder was
changed. query_ready remains true, but production writes are not healthy.

## After WA completed, September 11 01:44-01:46 UTC

WA's candidate chunk build completed and its backend exited. CA build
PID 4172572 now holds the oldest observed xmin, 11550271. Runtime
workers have advanced to 11675980. Because the horizon changed, one
additional native PubMed maintenance action was permitted after verifying
that no prior action remained. It used the same connection-local
five-minute statement and one-second lock deadlines, and returned in
50 ms with maintained=false, reason=xid_horizon, mode=segment_seal.
Log: `/tmp/commons-pubmed-after-wa-maintenance-20260911.log`.

At 01:44, PubMed active/pending L0 is still 1,024/1,024 pages with
22,087 semantic items pending. The latest committed updated_at is now
September 11 00:00:03.674 (PMC12422285), but fresh INSERT hard-frontier
errors persist through 01:44:54. This newer individual write does not
establish sustained recovery.

The arXiv root has also reached 1,024 active pages, with 512 pending pages
and 11,594 semantic items pending. Its latest observed updated_at is
01:32:30.101 (nlin/0406056). A separate bounded native operation on
`commons.data_arxiv__title_abstract__field_aware_bm25_idx` returned
xid_horizon in 22 ms. Log:
`/tmp/commons-arxiv-after-wa-maintenance-20260911.log`.
This proves its maintenance barrier, without claiming an arXiv INSERT
failure from a PubMed log line.

Native maintenance of the four small FL/Miami candidate roots found the
same barrier: FL docs returned xid_horizon directly; FL chunks and both
Miami roots rotated active L0, then their next pending-seal steps returned
xid_horizon. No native action remains active. Do not repeat the same
maintenance while CA holds this horizon or interrupt the healthy builder.
Recovery and autonomous convergence must be checked after CA completes.

## Automatic recovery after the final build, 02:54-02:58 UTC

CA's final index is now committed and no CREATE INDEX backend remains.
The oldest observed xmin at 02:55 belongs to a fresh background action,
with age zero. All four small FL/Miami semantic backlogs have converged
without another manual invocation. Serving writes and native semantic
completion have also resumed automatically; the latest inspected frontier
error is at 02:45:20.323 UTC.

PubMed's latest committed updated_at advanced from 02:55:30.908 to
02:58:01.496 across separate observations. arXiv has a committed update
at 02:54:27.032. At 02:58, arXiv active/pending L0 is 162/0 pages,
with 1,630 semantic pending; PubMed is 83/512 pages with 23,268 pending.
PubMed semantic telemetry reports a successful 256-record batch around
02:54 and zero failures. Pending values are estimates including ongoing
writes, so neither one count nor one successful write establishes full
convergence. Observe subsequent maintenance/writes before closing this.

Fresh duplicate-key errors at 02:49 and 02:51 concern the pre-existing
data_pubmed_doi_key constraint, not the II42 frontier. Candidate ownership
lock-timeout errors at 02:55 and 02:57 are our own rolled-back CA prepare
attempts: native semantic-query-accelerator maintenance holds an index
AccessShareLock. Do not classify these as serving-request failures or
stop the native worker to force the release through.
