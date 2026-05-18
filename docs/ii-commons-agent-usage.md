# II-Commons Agent Usage

This document explains how to use the II-Commons agent-facing retrieval package
from different agent runtimes. It exists because the same II-Commons retrieval
service is exposed through different extension surfaces depending on the agent:

- Codex uses a local plugin bundle with skills plus an MCP server declaration.
- Hermes Agent uses its own MCP and skill loading model.

The guidance below is the current supported shape for this repository.

## Supported Corpora

The packaged agent integration currently covers:

- arXiv
- PubMed
- policy

The reusable Codex package assets live in:

- `plugins/ii-commons/.codex-plugin/plugin.json`
- `plugins/ii-commons/.mcp.json`
- `plugins/ii-commons/skills/`
- `plugins/ii-commons/scripts/iic_rest.py`

Local Codex installation metadata such as marketplace entries or per-user
enablement config should stay outside this repository.

## Codex

### Integration Shape

This repository provides the reusable Codex plugin bundle in
`plugins/ii-commons/`.

For normal day-to-day use, install it as a user-level Codex plugin so it is
available to all Codex sessions for the same user, not just one repository.

The repository-owned source bundle is:

- the plugin manifest is `plugins/ii-commons/.codex-plugin/plugin.json`
- the MCP declaration is `plugins/ii-commons/.mcp.json`
- the packaged skills are under `plugins/ii-commons/skills/`

### Install and Enable

1. Copy the plugin bundle into a stable user-level plugin directory such as
   `~/plugins/ii-commons`.
2. Add a user-level marketplace entry in `~/.agents/plugins/marketplace.json`.
3. Enable the plugin in `~/.codex/config.toml`.
4. Restart Codex sessions after changing plugin config.

Recommended user-level marketplace entry:

```json
{
  "name": "ii-inc",
  "plugins": [
    {
      "name": "ii-commons",
      "source": {
        "source": "local",
        "path": "./plugins/ii-commons"
      },
      "policy": {
        "installation": "AVAILABLE",
        "authentication": "ON_INSTALL"
      },
      "category": "Research"
    }
  ]
}
```

Recommended `~/.codex/config.toml` entry:

```toml
[plugins."ii-commons@ii-inc"]
enabled = true
```

This key matches:

- plugin name: `ii-commons`
- marketplace name: `ii-inc`

This user-level layout is the recommended default because it makes the plugin
available to all Codex sessions for the same user account.

Do not treat repository-local marketplace files as the default installation
mode for this plugin. Repository-local setup is only an ad hoc development
pattern.

### Available Skills

After the plugin is enabled, Codex should expose:

- `$ii-commons`
- `$ii-commons-arxiv`
- `$ii-commons-pubmed`
- `$ii-commons-policy`

Use the top-level `$ii-commons` skill when the query may span multiple corpora.
Use the corpus-specific skills when the user intent is already clear.

### What Codex Uses Under the Hood

The intended path is:

1. Codex loads the user-installed plugin bundle.
2. Codex reads the MCP server config from `plugins/ii-commons/.mcp.json`.
3. The session uses II-Commons MCP tools for search, freshness, metadata, and
   markdown retrieval.
4. If MCP is unavailable, the skills fall back to
   `plugins/ii-commons/scripts/iic_rest.py`.

### Runtime Configuration

The REST fallback supports:

- `II_COMMONS_API_ROOT`
- `II_COMMONS_API_KEY`

Use `II_COMMONS_API_ROOT` when targeting local or staging deployments.
Use `II_COMMONS_API_KEY` only when the deployment requires bearer-token auth.

### Example Codex Requests

- `Use $ii-commons to compare California and Texas policy on gig workers.`
- `Use $ii-commons-arxiv to find recent CUDA graph optimization papers.`
- `Use $ii-commons-pubmed to review GLP-1 cardiovascular outcomes.`
- `Use $ii-commons-policy to find Washington state overtime rules.`

### Troubleshooting

If your Codex client does not pick up the plugin, check:

- `~/plugins/ii-commons` exists and contains the plugin bundle
- `~/.agents/plugins/marketplace.json` points to `./plugins/ii-commons`
- `~/.codex/config.toml` enables `ii-commons@ii-inc`
- the session was restarted after config changes

## Packaging Boundary

The repository-owned Codex assets are:

- `plugins/ii-commons/.codex-plugin/plugin.json`
- `plugins/ii-commons/.mcp.json`
- `plugins/ii-commons/skills/`
- `plugins/ii-commons/scripts/iic_rest.py`

The operator-local Codex installation assets are:

- `~/.agents/plugins/marketplace.json`
- per-user Codex enablement config such as `~/.codex/config.toml`
- the user-level plugin installation directory such as `~/plugins/ii-commons`

Only the first group should live in this repository.

## Hermes Agent

### Integration Shape

Hermes Agent should not consume the Codex plugin manifest directly.

For II-Commons, the preferred Hermes integration is:

1. configure the II-Commons MCP server in `~/.hermes/config.yaml`
2. expose the II-Commons `SKILL.md` directories to Hermes

This reuses the same retrieval backend without creating a second source bridge.

### Configure the MCP Server

Add an MCP server entry in `~/.hermes/config.yaml`:

```yaml
mcp_servers:
  ii_commons:
    url: "https://commons.kalos.art/api/mcp/"
```

If a deployment requires authentication, add request headers there according to
your Hermes MCP configuration format.

### Expose the Skills

Hermes can use skills in either of these ways:

1. Copy the skill directories from `plugins/ii-commons/skills/` into
   `~/.hermes/skills/`.
2. Or point Hermes at the repository skill directory through
   `skills.external_dirs`.

Recommended `~/.hermes/config.yaml` shape:

```yaml
skills:
  external_dirs:
    - /home/juanjuan/II-Commons-dev/plugins/ii-commons/skills
```

This keeps the repo as the source of truth and avoids copying files.

### Tool Availability

When Hermes loads the configured MCP server, the II-Commons MCP tools become
available through the Hermes MCP tool registry.

If your Hermes invocation restricts toolsets, make sure the configured MCP
server is still included for that run. In practice, the safe rule is:

- do not narrow toolsets unless you need to
- if you do narrow them, include the II-Commons MCP server for that invocation

### Recommended Usage Pattern

Use Hermes with:

- the II-Commons MCP server for tool calls
- the repo-provided II-Commons skills for routing guidance

That gives Hermes the same corpus routing and retrieval guidance already
packaged for Codex, while staying native to Hermes runtime conventions.

### Hermes-Native Plugin

A Hermes-native plugin is optional, not required.

It only becomes worth building if you want extra Hermes-only behavior such as:

- one-command installation/bootstrap
- plugin-managed skill registration
- Hermes-specific commands or hooks

For retrieval itself, `MCP + SKILL.md` is the simplest and most maintainable
shape.

## Why Keep This in Repository Documentation

Yes, this should be maintained as a durable repository document.

Reasons:

- Codex and Hermes have materially different extension models.
- Agent operators need a stable installation and usage reference.
- Integration drift is easy to introduce when one agent path changes but the
  others are not updated.
- This repository already owns the agent-facing packaging, so the usage contract
  should live next to the implementation.

## Recommended Maintenance Rule

Whenever the agent packaging changes, update this document together with:

- plugin manifest changes
- skill inventory changes
- MCP endpoint changes
- auth/bootstrap changes
- newly supported agent runtimes
