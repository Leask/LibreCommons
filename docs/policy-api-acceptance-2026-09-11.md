# Policy API acceptance, September 11, 2026

This records the initial acceptance checkpoint. The subsequent English-first
language correction, 567-test regression, 62-check deployments and exact-scope
CA/WA retirement are documented in the
[follow-up release report](policy-language-and-retirement-2026-09-11.md),
including the remaining intermittent PubMed index-write issue.

## Scope and version

The twelve changed corpora were published as release `r260908`; unchanged
Texas brings the public policy catalog to thirteen corpora. This review
exercises deployed APIs rather than treating index readiness as application
acceptance. No retrieval algorithm, score, index option or corpus data was
changed during acceptance.

Application commits:

- `d5f1ee70`: thirteen-corpus integration.
- `065eb2a1`: proxy-safe protocol redirects and independent worker scheduling.
- `7df9a083`: original-language search terms in the agent prompt.

At this checkpoint, Sai-dev, AWS dev and AWS prod ran
`7df9a083e5385b888a69b820ebccca98f1079ac7`. Sai-dev retains its existing
single-primary configuration. The full local regression uses primary plus
standby through a temporary SSH tunnel; AWS API deployments retain both
private database addresses, with workers writing only to primary.

## Results

The final complete pytest run passed **558 tests in 329.47 seconds** at
04:36:03 UTC. This supersedes the earlier split 550-test run. It includes
the new proxy and scheduler regression cases, all policy integrations,
existing arXiv/PubMed flows, A2A sessions, streaming, worker claims and
upstream gates. Log: `/tmp/commons-full-regression-20260911.log`; completion:
`/tmp/commons-full-regression-20260911.result.json`.

Deployed Sai-dev acceptance passed **59 checks**, followed by the additional
multilingual KZ conversation. Tests use public HTTP with no direct database
access or BYOK credentials:

- All thirteen corpus filters: REST search, complete metadata, mixed-case ID
  parsing, JSON/plain Markdown, MCP search and Markdown retrieval.
- REST/MCP result IDs and order agree for identical uncached requests.
- Combined corpus search, invalid jurisdiction/non-string input rejection,
  refine/rerank, public OpenAPI enum, agent-card discovery and UTC cutoffs.
- Natural-language A2A routing for all thirteen corpora without specifying
  tool names or raw jurisdiction enum values in the user question.
- Citation IDs resolve to real metadata; SG/KZ/EU/Miami-Dade follow-ups
  retrieve metadata and chunks of the first previously cited document,
  without repeating its ID in the follow-up question.
- Streamed `answer` artifacts equal the completed task's stored answer.
  Reasoning/status text is tracked separately from answer text.
- A UN document display request invokes the Markdown placeholder tool and
  expands to the same full Markdown returned by the REST endpoint.
- A Chinese KZ question preserves the Russian search term
  `защита персональных данных`, returns Chinese explanations and valid KZ
  citations, and retrieves document-local passages on follow-up.
- Five representative browser document routes return HTTP 200 with their
  expected IDs. All thirteen sitemap indexes return valid XML. Separate
  arXiv/PubMed uncached REST smoke queries return results.

The reusable verifier is `scripts/verify_policy_api.py`; instructions are in
`tests/api/README.md`. Raw reports are retained locally:

- `/tmp/commons-policy-public-final-20260911.json`
- `/tmp/commons-policy-multilingual-20260911.json`
- `/tmp/commons-policy-additional-http-20260911.json`

These are smoke observations, not a throughput benchmark. In the second
Sai-dev run, thirteen no-AI REST searches took 0.486–1.285 seconds, median
0.681 seconds. A combined search took 2.156 seconds. MCP measurements include
both search and a Markdown request: 0.958–2.027 seconds, median 1.468 seconds.
First answer text in the search conversations arrived after 3.398–7.477
seconds; complete initial answers took 9.482–36.724 seconds. Follow-ups and
full-text display are separate turns, not part of the initial answer timing.

## Problems found and corrected

### TLS proxy redirects

The original public `/api/mcp` request received a 307 redirect to
`http://commons.kalos.art/api/mcp/`. Caddy then redirected HTTP to HTTPS with
a 301, changing POST to GET and resulting in 405. Local HTTP tests did not
exercise this proxy boundary.

MCP and A2A slash normalization now uses a relative 307. Method, body and
query string survive without trusting arbitrary forwarded headers or
introducing another protocol endpoint. Six regression combinations cover
GET/POST/DELETE for both protocol mounts through a simulated TLS proxy.

### Worker cycle barrier

Sai-dev's arXiv OCR job for `1806.07864` occupied a CPU-heavy preprocessing
thread for an extended period. The event loop itself could yield, but the
shared scheduler awaited every worker before starting any worker's next
cycle. Other workers therefore stopped progressing after completing their
current tasks.

Each worker now advances in its own serial loop. One worker never overlaps
its own cycles; unrelated workers need not await slow OCR. Existing claim
leases, upstream gates, retry intervals and PDF execution order are unchanged.
Tests cover independent progress, failure/retry, non-overlap and cancellation
cleanup. After deployment, PubMed continued completing work while arXiv
deferred or processed separate documents; both committed update timestamps
advanced. This does not claim the pathological PDF conversion itself became
faster or that every upstream request must succeed.

### Multilingual prompt contradiction

The corpus guide allowed original-language legal terms while an older
instruction required every search keyword to be English. The latter rule
was narrowed to tool/parameter names and special commands. Original-language
search terms are allowed; reply language is still based on the latest user
message. A live Chinese/Russian KZ conversation verified the resulting call.

## Source-quality limitations

API success and valid citations do not establish the legal correctness,
completeness or current applicability of every source record.

- Some legacy EUR-Lex titles contain mojibake, for example
  `Policy:EU:73f01669-ab22-46e0-b73e-1acfafb1cff5`. The API returns the stored
  title; this needs source-level encoding cleanup rather than transport
  changes or speculative string replacements in result packing.
- Some imported legal attributes need source review. For example, AIFC
  `Perimeter Guidance` (`Policy:KZ:93360f90-33e8-55f7-96e3-2b5def102da5`)
  is classified as `statute`/`binding`, and EAEU departmental landing pages
  can be classified as binding regulations. These labels may be too broad;
  they were not independently established by this API test. Do not infer
  present legal obligations solely from those metadata fields.
- Some source titles are filenames or URLs. The multilingual KZ query's
  second result was weaker than its first; the model acknowledged this.
  Successful routing is not a guarantee that every topic has strong coverage.
- FL, Miami, Miami-Dade, US guidance and SG cutoffs can be null because no
  reliable publication date was supplied. The API intentionally does not
  substitute ingestion or snapshot dates. Historical EU/UN corpora remain
  historical, and a `null` cutoff does not mean an empty corpus.

No mass text/metadata rewrite or index rebuild was performed during testing.
Source-quality corrections should retain provenance and be reviewed separately.

## Runtime cleanup

All 24 changed policy roots had zero pending semantic completions and no
index build remained active. Primary `ii42.runtime_accelerators` was restored
to `[]`; local batch size remains 4. Runtime status confirmed zero remote
services/in-flight requests before stopping only
`commons-ii42-encoder-gpu0` and `commons-ii42-encoder-gpu3` on the GPU host.
GPUs 1 and 2 and other workloads were untouched. Serving arXiv/PubMed writes
continued; their ordinary ongoing maintenance debt is distinct from the
completed static policy release.

The temporary standby SSH tunnel was closed after the full regression run.
No temporary database access configuration or GPU encoder process is needed
for normal application operation.

## AWS deployment verification

AWS dev deployment workflow
[34562344558](https://github.com/Intelligent-Internet/II-Commons-dev/actions/runs/34562344558)
succeeded. Infrastructure revision `6cc5207677967c47f5e9f91a74640cd039177aa4`
deployed the application image above. Argo reports Synced/Healthy, with one
API, one frontend and two hamster pods using that image.

All **60 public checks passed** against `https://commons-aws-dev.ii.inc`,
finishing at 04:39:10 UTC. This includes all thirteen corpus conversations
and the additional multilingual KZ conversation. Report:
`/tmp/commons-policy-aws-dev-20260911.json`.

Both hamster pods continued successful PubMed cache cycles while arXiv
deferred for upstream availability. The sampled worker logs contained no
errors. API logs also contain unrelated crawler requests for unsupported
preview identifiers, such as `SRP095179`; these are not successful preview
requests and are not hidden by the passing policy checks.

AWS prod reused the exact images validated in dev, through workflow
[34563237903](https://github.com/Intelligent-Internet/II-Commons-dev/actions/runs/34563237903).
Infrastructure revision `fed0890aab89e588e87487229f99601db5c3b84a` changed the
production image tags. At 04:46:20 UTC Argo was Synced/Healthy and all seven
application pods had the expected image: two API, two frontend and three
hamster pods. Both API processes completed startup, retaining primary and
standby database configuration. Worker writes and coordination remain on
primary. Other deployment configuration was preserved.

Production's additional HTTP checks passed: all thirteen sitemap indexes,
five representative document pages, uncached arXiv/PubMed queries and the
expected anonymous `/api/auth/me` 401. All three new hamster pods produced
successful arXiv/PubMed cache cycles; sampled logs had no errors. The OAI
workers reported no pending harvest dates through September 10.

All **60 production public checks passed**, finishing at 04:49:21 UTC.
Report: `/tmp/commons-policy-aws-prod-20260911.json`. A separate request to
the SG conversation's `/api/session/{context_id}` returned 200 and both
persisted history turns. Post-test API log samples contained no errors.
The release heartbeat `commons` was deleted after acceptance completed.

Deployment and supplementary evidence:

- `/tmp/commons-policy-prod-rollout-20260911.json`
- `/tmp/commons-policy-prod-workers-20260911.json`
- `/tmp/commons-policy-prod-additional-20260911.json`

Observed public timings (one request per corpus; not a load benchmark):

| Environment | REST no-AI min / median / max | Combined REST | Initial A2A answer range | First answer text range |
| --- | --- | --- | --- | --- |
| AWS dev | 0.212 / 1.096 / 6.638 s | 1.152 s | 9.944–24.541 s | 3.840–14.052 s |
| AWS prod | 0.203 / 0.332 / 1.371 s | 2.351 s | 9.703–23.048 s | 3.789–10.712 s |

The slower dev sample is retained as observed evidence; its cause was not
established in this correctness run. These samples do not justify changing
ranking/index configuration or claiming a throughput improvement. Initial
A2A timings exclude follow-ups and the separate multilingual test.
