# MCP servers for development

This repo ships MCP (Model Context Protocol) configuration so AI coding
tools (VS Code/Copilot, Cursor, Claude Code, Codex, etc.) can work with the
services this project uses. Config files:

- `.mcp.json` — portable config (Claude Code, Codex, Copilot, most clients)
- `.vscode/mcp.json` — VS Code format (prompts securely for the Render key)
- `.cursor/mcp.json` — Cursor format

## Servers included

| Server | Purpose | Auth |
|---|---|---|
| **github** | Repos, issues, pull requests, Actions for `enqodex-svg/digital-udhaar-register` | OAuth sign-in on first use (VS Code/Cursor), or a GitHub PAT as Bearer token |
| **neon** | Inspect/manage the production PostgreSQL database (scoped to project `orange-wave-84747730`) | OAuth sign-in on first use |
| **render** | Manage the Render web service: deploys, logs, env vars, metrics | Render API key (Account Settings → API Keys), supplied via `RENDER_API_KEY` env var — never commit the key |
| **playwright** | Browser automation to test the GUI end-to-end | None (runs locally via `npx @playwright/mcp`) |

## Setup

1. Open this repo in your editor/agent. It should detect the MCP config and
   offer to start the servers.
2. For **github** and **neon**, complete the browser OAuth sign-in when
   prompted.
3. For **render**, create an API key at
   https://dashboard.render.com/u/settings (API Keys section), then either:
   - VS Code: paste it when the secure prompt appears, or
   - other clients: `export RENDER_API_KEY=<your key>` before launching.
4. **playwright** needs Node.js; it downloads on first run via `npx`.

## Safety notes

- No secrets are stored in this repo. Keys come from OAuth or environment
  variables only.
- The Neon server is scoped to this project's database. For read-only work,
  append `&readonly=true` to its URL in your local config.
- Treat Render/Neon write tools with care: they act on the live preview
  deployment and its database.
