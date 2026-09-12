# AGENTS.md

This document gives future AI agents project context for `II-Commons`,
especially the search-agent/API workstream. It captures architecture intent,
development expectations, and integration patterns.

## 1. What This Project Is

`II-Commons` is a knowledge infrastructure project for:
- data ingestion and document cache maintenance
- II42 indexing and ranked retrieval
- retrieval services for downstream RAG/agent use

In this repository, a key production surface is the API agent service
(`api`) that exposes:
- REST query and document endpoints
- MCP tools
- A2A agent interface

Current search-oriented sources include:
- `arxiv` (research papers)
- `pubmed` (biomedical literature)
- `policy` (legal/policy and public-register corpora registered centrally in
  `lib/policy_catalog.py`, with shared document/chunk retrieval)

## 2. Core Architecture Principles

### 2.1 Source integration pattern

New search sources should be integrated through **shared source modules in
`lib/` plus direct dispatch in `api`**, not external HTTP bridges.

In the current layout, follow this pattern:
- source-specific retrieval logic lives in:
  - `lib/arxiv.py`
  - `lib/pubmed.py`
  - `lib/policy.py`
- shared AI, document, DB, and retrieval helpers live in:
  - `lib/llm.py`
  - `lib/prompts.py`
  - `lib/reranker.py`
  - `lib/document.py`
  - `lib/db.py`
  - `lib/retrieval.py`
- `api/agent.py` owns agent-facing orchestration and tool dispatch
- `api/service.py` owns REST, MCP, and A2A service assembly

### 2.2 Unified retrieval contract

All sources should conform to a common retrieval contract:
- accept standardized query/options payloads
- return normalized result structures
- support metadata and markdown retrieval by unified identifier

### 2.3 Identifier protocol

IDs are first-class integration boundaries. Use the public identifier forms,
for example:
- `arxiv:...`
- `PMCID:PMC...`
- `PMID:...`
- `policy:us-ca:<uuid>`

Update shared identifier parsing and downstream dispatch whenever adding a new
identifier type.

### 2.4 Retrieval control model

Do not force a rigid "mode switch" API. Keep the existing wrapper approach:
- expose retrieval controls, filters, and result limits to the agent/tool layer
- let the LLM choose retrieval behavior per query

### 2.5 Infrastructure reuse first

If a new source uses the same II42/rerank stack as existing sources, reuse
global infrastructure and avoid source-specific duplication.

## 3. Development Guidelines for New Data Sources

When integrating a new source, follow this sequence:

1. Validate database/schema/index readiness and filter dimensions.
2. Implement or extend the source module in `lib/<source>.py`.
3. Add API + MCP + A2A dispatch paths in:
   - `api/agent.py`
   - `api/service.py`
4. Add ID parsing and source dispatch for:
   - `get_meta_by_id`
   - `get_markdown_by_id`
   - in-document chunk search (if source supports chunk-level retrieval)
5. Update agent-facing descriptions/prompts so model routing is explicit.
6. Add real integration tests and run regressions.

## 4. Testing and Validation Policy

For source integration paths, prefer **real integration tests**:
- no mock-only validation for core retrieval behavior
- tests should hit real DB/index dependencies
- verify REST, MCP, and A2A paths for parity

Each major integration should include:
- query-path tests (II42 retrieval + filters)
- unified ID parse/lookup tests
- metadata/markdown tests
- in-document chunk retrieval tests (when applicable)

Test layout is unified at the repository root:
- `tests/lib`
  - shared library and source-module tests
- `tests/api`
  - REST, MCP, A2A, and agent-service tests
- `tests/hamster`
  - ingestion orchestration and markdown/maintenance worker tests

## 5. Prompt and Tooling Guidance

When updating tool/function descriptions, focus on:
- what the function does
- what input it needs
- what output it returns

Avoid exposing low-level index implementation details in tool descriptions
unless operationally necessary.

System prompts should include clear source-scope guidance so the model can route
queries to the most relevant corpus.

## 6. Code Quality and Style

- Follow established project style in each submodule.
- Keep code maintainable, explicit, and testable.
- Use UTF-8 encoding.
- Prefer single quotes unless double quotes are required.
- Python code should follow PEP 8.
- Run relevant tests after code changes.

## 7. Documentation Policy

- Project documentation should be written in English.
- For major features/integrations, keep a dedicated plan/spec document and keep
  it updated as implementation evolves.
- Keep docs focused on architecture, behavior contracts, and operational usage.

## 8. Ongoing Priorities (Roadmap-Level)

- Continue expanding high-value data sources via the same direct-dispatch
  source-module pattern.
- Maintain behavior parity across REST/MCP/A2A interfaces.
- Strengthen observability for retrieval planning and result composition.
- Keep unified ID and dispatch contracts stable as source count grows.
