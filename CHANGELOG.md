# Changelog

All notable changes to spakona. Dates are release dates.

## 0.1.2 (2026-12-08)

### MCP
- The server no longer exits on malformed input: `initialize` with `null` params, an unexpected exception inside a tool, or any other internal error now gets a JSON-RPC answer (`isError` tool result or `-32603`) and the session continues. Details go to stderr.
- Blank lines between messages are ignored; a JSON array (batch, removed from MCP in 2025-06-18) gets `-32600 Invalid Request` instead of a parse error; non-object `params` gets `-32602`.
- `initialize` returns `instructions`: the short init → baseline → check → explain workflow and the "potential, not confirmed" rule from AGENTS.md.
- Write tools (`save_inventory`, `init_provider`, `save_baseline`) are annotated `destructiveHint: false` and `openWorldHint: false`, since they never overwrite or delete.
- Tested against the official MCP Python SDK client (2.3.0): initialize, tools/list, ping, tool calls and tool errors.

### Build
- CI and release workflows moved to the Node 24 versions of the GitHub actions (checkout v5, setup-python v6, upload-artifact v6, download-artifact v7).
- `Dockerfile` for running the MCP server in a container (used by Glama's automated checks): installs the pinned PyPI release and starts `spakona-mcp` with `/workspace` as the root.

## 0.1.1 (2026-12-08)

### MCP
- `spakona mcp` runs the MCP server (same as `spakona-mcp`), so `uvx spakona mcp` works from the package name.
- `--root` is optional: without it the server uses the directory the host starts it in, and refuses to start in the home folder or the filesystem root.
- README: per-agent setup (Claude Code, Codex, Cursor, VS Code, Claude Desktop) and the MCP Registry name `io.github.getspakona/spakona`.
- `server.json` for the official MCP Registry.

### Package
- Homepage link now points to https://spakona.dev (the old getspakona.dev address doesn't resolve).

## 0.1.0 (2026-12-05)

First public release.

### Contract checks
- Compare a saved OpenAPI baseline with a newer spec and map changes to TypeScript call sites: literal `fetch`/`axios` URLs and Stripe SDK calls.
- Breaking rules: operation removed, required parameter added, required request property added, response property removed or retyped, at the top level and up to three levels below it.
- Additive rules: new enum values and newly nullable response properties, listed where the code reads the field (`--include-unread-additive` for all).
- Deprecation rules for operations, parameters, request and response properties marked `deprecated: true`.
- Composed schemas (`allOf`, `anyOf`, `oneOf`) are resolved, so a response that becomes a union isn't reported as every property removed. Whole-schema replacements and dropped union variants are grouped into one finding.

### Specs and setup
- `spakona init` (and MCP `init_provider`) creates a provider definition from an OpenAPI file or URL.
- Small baselines: from an `https://` URL a baseline stores the URL and the document's sha256 (about 350 bytes for Stripe instead of about 9 MB) and `check` refuses a document whose hash changed; from a local file it embeds the spec without descriptions or examples (about a quarter of the size) and keeps only a repository-relative path. Baseline `schema_version` 2; version 1 baselines still load. `baseline --embed` embeds a URL spec.
- `--spec` and `--latest` accept `https://` URLs. With `latest_spec_url` in a provider definition, `check` pulls the provider's current spec, cached and revalidated; `--offline` uses the cache.

### Stripe SDK
- Follows Stripe clients across files, path aliases, workspace packages, factories and typed fields; maps calls to operations through Stripe's `x-stripeOperations` metadata.
- Tracks which fields a call's result is read through; findings on fields the code never reads are labelled `endpoint_match_field_not_read` and don't fail CI.

### Field reads
- Field reads are tracked on literal `fetch` (`res.json()`, destructuring, `(await fetch(url)).json()`) and `axios` (`{ data }`, `res.data.x`) results, so a fixed fetch-based call can pass. When the result escapes, the call stays flagged and the report says why (`result_use_reason`).

### Interfaces
- CLI (`spakona`) and MCP server (`spakona-mcp`) on the same engine. CI exit code 2 with `--fail-on-match`, `--fail-on-deprecation` and `--fail-on-additive`; nested matches fail CI only with `--fail-on-nested`, and the text report lists them in a separate "Held back, not gating" section so it never contradicts the `CI:` line. The report's `ci` block says what failed and what was held back.
- `check` prints a human report by default: matching changes with file and line, files scanned, build-output folders skipped, unresolved calls, and a plain warning when no call to the API was recognised. `--json` prints the full report. Scan results now include `files_scanned`, `excluded_dirs` and `possible_wrapper_calls` (a heuristic count of calls through HTTP-named clients the scanner doesn't follow; any such call makes coverage partial).
