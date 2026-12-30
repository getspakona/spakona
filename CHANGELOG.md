# Changelog

All notable changes to spakona. Dates are release dates.

## Unreleased

- `spakona init stripe` sets Stripe up in one command: it reads the API version from the code (`apiVersion`) or the installed `stripe` package, saves the provider and the matching baseline, and runs the first check. When the version is unclear, or services run different ones, it stops and asks for `--api-version` instead of guessing. MCP: `setup_stripe`.
- Stripe SDK methods whose names differ from Stripe's spec are now mapped, 91 in all: `invoices.retrieveUpcoming`, `subscriptionItems.createUsageRecord`, `customers.createTaxId`, `accounts.createLoginLink` and others. The first two were removed in Basil and used to show only as "not mapped".
- Webhooks: payload reads are found on `event.data.object` without a cast (inside `case 'invoice.paid':` or `if (event.type === ...)`), straight off `event.data.object`, and where `Stripe` types come from a package that re-exports them.
- Webhooks: with the endpoint's API version (`--webhook-version`, or an `api_version` in code that creates the endpoint), `check` reports payload fields the code reads that Stripe doesn't send in that version (`webhook_property_missing`). These count for `--fail-on-match`. Without it, the report says the version is unknown.
- `webhooks.constructEvent` no longer counts as an unmapped API call.
- Anonymous, opt-out usage telemetry for `check` and the MCP server. The first run sends nothing: the CLI prints a notice, and the MCP server returns one as `telemetry_notice` in its first tool result for the agent to pass on; CI and `--offline` runs never send. Turn it off with `spakona telemetry disable`, `SPAKONA_NO_TELEMETRY=1`, `DO_NOT_TRACK=1` or `--no-telemetry`. Every event is listed at https://spakona.dev/telemetry. No new dependency.
- The MCP server has a `spakona://telemetry` resource that states what it sends.
- Added an agent skill, `skills/spakona/SKILL.md`, and a one-paste setup prompt in the README.
- AGENTS.md: start from the `ci` block, don't quote `summary` as the number of breaks, and find Stripe's spec tag from the SDK release.

## 0.1.3 (2026-12-21)

Fixes from running spakona on public repos before launch (Cal.com, Helicone, Dub, Formbricks).

### Fewer false positives
- A Stripe SDK call whose result is thrown away (`await stripe.subscriptions.update(...);`) is no longer reported as "field use unknown". On Cal.com this removed 5 of 12 breaking findings.
- Existence checks on a result (`if (!sub)`, `if (sub)`, `sub == null`, `typeof sub`, `sub && ...`, `sub ? ... : ...`) no longer count as passing it on.
- New applicability `endpoint_match_field_not_named`: when a result is passed on whole and no code in the repository names the removed field, the finding is held back (listed, not gating) instead of failing `--fail-on-match`. `--fail-on-unnamed` restores the old behaviour. On Cal.com this held back 5 more; 2 stay breaking because the field names appear elsewhere in the repo.
- "Field use unknown" now says why for SDK calls too (not assigned, passed on, reassigned, spread, function too long).

### Reads it used to miss
- Reads on values typed as a Stripe object are checked against the object's schema: `event.data.object as Stripe.Invoice` (webhook payloads), parameters typed `Stripe.Subscription`, and arrays of them read through `.filter`/`.map`/`.forEach`/`for…of`. Findings use method `TYPE`, path `Stripe.<Type>`, rule `object_property_removed`. On Helicone this found `invoice.subscription_details` in the webhook handler and `subscription.discount` in an admin report, both previously found only by hand.

### Stripe clients from functions (CFFN-123)
- A function, arrow function or class method that returns a Stripe client is now followed as the client: declared return type `Stripe` (or `Promise<Stripe>`), a body that creates `new Stripe(...)`, or one that returns a known client. Covers `this.getStripe().subscriptions.list(...)`, `const stripe = getStripe()` in the same file, and `stripe().subscriptions.retrieve(...)` imported from another module.
- Workspace packages resolve by their `package.json` name and `exports`/`main`, so `import { stripe } from "@acme/utils"` reaches the package's source. Before, these calls were silently missed: Gitpod 0 → 7 calls, Neat 0 → 3, Cap 1 → 164.

### Removals the Stripe SDK spec still lists
- Stripe's `spec3.sdk.json` still lists `invoice.subscription`, which the 2025-03-31.basil changelog removed (replaced by `invoice.parent.subscription_details.subscription`). Comparing across that version now reports it as removed, in responses and on `Stripe.Invoice` values such as webhook payloads. The JSON `coverage.known_removals_applied` lists each such correction with its changelog link. Helicone (acacia → latest) gains 2 findings: a webhook handler and an invoicing manager that read `subscription`.

### Report
- When neither spec has Stripe's SDK metadata, `check` says to use `openapi/spec3.sdk.json` instead of `spec3.json`.
- The read list next to a call puts the finding's field first.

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
