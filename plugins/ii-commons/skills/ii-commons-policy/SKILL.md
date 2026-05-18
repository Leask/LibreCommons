---
name: ii-commons-policy
description: Search US state policy documents through II-Commons and retrieve policy metadata or markdown. Use for California, Texas, or Washington policy research, legal text discovery, labor or benefits rules, education or health policy questions, jurisdiction comparison, and detailed policy document analysis.
---

# II-Commons Policy

Use this skill for II-Commons policy retrieval. Prefer the `query_policy` MCP tool. Use `../../scripts/iic_rest.py` only when MCP tools are unavailable.

## Workflow

1. Search with a policy-focused topic.
- Use `topic` as a concise issue, rule, statute, or policy question.
- Use `max_results` between 5 and 20 unless the user asks for a different size.
- Keep `refine_query=true` and `rerank=true` for REST/MCP calls unless debugging retrieval behavior.

2. Apply jurisdiction filters deliberately.
- `jurisdictions`: use `US-CA`, `US-TX`, and `US-WA`.
- Apply jurisdiction filters when the user names a state or asks for comparison across supported states.
- Leave `jurisdictions` unset for exploratory searches across the full policy corpus.

3. Read markdown when needed.
- Fetch markdown for close reading, section extraction, citation grounding, or cross-jurisdiction comparison.
- Search results may return identifiers like `Policy:US-CA:<uuid>`.
- For direct lookup, the public identifier form is `policy:us-ca:<uuid>`.

4. Report as source material, not legal advice.
- Present retrieved policy text, summaries, and comparisons as document evidence.
- Do not present conclusions as legal advice or jurisdiction-specific compliance guidance.

## MCP Shape

Typical `query_policy` arguments:

```json
{
  "topic": "state overtime rule for agricultural workers",
  "max_results": 10,
  "options": {
    "refine_query": true,
    "rerank": true,
    "jurisdictions": ["US-CA"]
  }
}
```

Typical markdown call:

```json
{
  "identifier": "policy:us-ca:00000000-0000-0000-0000-000000000000"
}
```

## REST Fallback

```bash
python3 plugins/ii-commons/scripts/iic_rest.py query-policy "state overtime rule for agricultural workers" --max-results 10 --jurisdictions US-CA
python3 plugins/ii-commons/scripts/iic_rest.py markdown "policy:us-ca:00000000-0000-0000-0000-000000000000"
```

Read `../../references/api.md` if you need exact endpoint details or local/staging override instructions.
