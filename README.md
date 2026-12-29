# spakona

**Before you bump your Stripe API version, see which of your TypeScript calls the change hits.**

[spakona.dev](https://spakona.dev) · [PyPI](https://pypi.org/project/spakona/) · [GitHub Action](https://github.com/marketplace/actions/spakona-check) [![spakona MCP server](https://glama.ai/mcp/servers/getspakona/spakona/badges/score.svg)](https://glama.ai/mcp/servers/getspakona/spakona)

> **Licence:** spakona is source-available under ELv2: free to use and self-host for any purpose, including commercial; you can't offer it as a hosted service. [Licence FAQ](#licence)

spakona is a local CLI and MCP server for TypeScript repositories. It compares two versions of an API your code uses: for Stripe it finds them itself, for other APIs you give it two OpenAPI files. It reports which breaking contract changes touch call sites it can find in your code, and it says plainly where it isn't sure.

**Status:** v0.1.3, alpha. Source-available under the [Elastic License 2.0](LICENSE). It runs on your machine. When you run `check`, it pulls the provider's current published OpenAPI document (if you've told it where that lives); it does not watch providers in the background, prove runtime compatibility, or write migration code.

## Quick start

Requirements: Python 3.11+ (PyYAML is installed as a dependency).

**Stripe**, in the repository you want to check:

```bash
python3 -m pip install spakona
spakona init stripe
```

That finds the Stripe API version the code runs (from `apiVersion`, or the installed `stripe` package), saves the matching baseline, and lists the changes between it and Stripe's newest version that touch your code. No spec files to find. If it can't tell the version, or your services run different ones, it stops and asks you to pass `--api-version`. `stripe` packages before 12 use your Stripe account's default version when the code sets none, which only you can look up.

**Any other API** with an OpenAPI document:

```bash
spakona init --repo /path/to/repo --spec https://example.com/openapi.json --sdk-package example-sdk
spakona scan --repo /path/to/repo --text
spakona baseline --repo /path/to/repo --name orders --spec /path/to/old-openapi.yaml
spakona check --repo /path/to/repo --name orders --latest /path/to/new-openapi.yaml
spakona explain --repo /path/to/repo --name orders --latest /path/to/new-openapi.yaml --finding-id ID_FROM_CHECK
```

`--spec` and `--latest` take a local file or an `https://` URL.

`check` prints a short report: which changes touch your code (file and line), what it scanned, which folders it skipped, and which calls it couldn't resolve. When it recognises no call to the API at all, it says the result tells you nothing rather than calling it clean. It also counts calls through HTTP-named clients and wrappers (`httpClient.sendRequest`, `apiClient.get`) that it doesn't follow. That count is a rough heuristic, not resolved calls. Add `--json` for the full machine-readable report.

```text
stripe: baseline "pinned" → latest 2025-11-17.clover

  0 of 214 contract changes touch calls spakona can see.

Scanned   412 TypeScript files · 38 stripe calls recognised (36 SDK, 2 fetch/axios)
Skipped   build/ (88 .ts files): build output, excluded by default
Not seen  ~240 calls through HTTP clients or wrappers (apiClient.get 180, httpClient.post 60)
          Spakona doesn't follow these, so it can't tell which ones go to this API.
          5 templated URLs, 2 files with dynamic fetch/axios → spakona scan --text

Coverage is partial: "nothing found" is not "safe to upgrade".
```

(Illustrative output; the numbers depend on your repository.)

## Check against the provider's latest spec

Set the baseline to the spec for **the API version your code is pinned to**, and let `check` pull the provider's current spec each run:

```bash
# What `spakona init stripe` does for you, by hand: the stripe/openapi tag for 2025-05-28.basil
spakona baseline --repo . --name stripe --provider stripe \
  --spec https://raw.githubusercontent.com/stripe/openapi/v1773/openapi/spec3.sdk.json

# Pulls latest_spec_url from .spakona/providers/stripe.json, then compares
spakona check --repo . --name stripe --fail-on-match
```

- `check` with no `--latest` uses the `latest_spec_url` of the provider saved with the baseline (or `--provider ID`).
- Pulled specs are cached in `.spakona/cache/specs/` and revalidated with `ETag`/`Last-Modified`, so an unchanged spec isn't downloaded again. `--offline` uses the cached copy without the network.
- The report's `latest` block records the URL, when it was fetched, its SHA-256 and the spec's own `info.version`.
- Only `https://` URLs on public hosts are fetched (no embedded credentials, no private or loopback addresses), up to 32 MiB.
- A baseline built from a year-old spec instead of your pinned version mostly reports changes your code never saw. Pin it to what you actually run.

Try it without any credentials using the bundled example:

```bash
demo=$(mktemp -d)
cp examples/orders/app.ts examples/orders/baseline.yaml examples/orders/latest.yaml "$demo/"
spakona scan --repo "$demo"
spakona baseline --repo "$demo" --name demo --spec "$demo/baseline.yaml"
spakona check --repo "$demo" --name demo --latest "$demo/latest.yaml"
```

## Bring your own providers

Stripe is the only provider spakona knows by name (`init stripe`). Matching a contract change to your code works from the hosts in the OpenAPI files' `servers` entries, so no provider setup is needed for `check`.

Provider definitions are optional labels. They group scan results by service, let the scanner recognise SDK imports, and tell `check` where the provider's latest spec lives.

The quickest way to make one is `init`, from the provider's OpenAPI document:

```bash
spakona init --repo . --spec https://raw.githubusercontent.com/stripe/openapi/master/openapi/spec3.sdk.json \
  --id stripe --sdk-package stripe
```

- Hosts come from the spec's `servers` (server variables filled with their defaults). Relative server URLs are skipped with a warning.
- SDK package names aren't in a spec, so pass each with `--sdk-package`.
- A `--spec` URL also becomes `latest_spec_url`, unless you pass `--latest-url`.
- `--baseline NAME` saves the same spec as a baseline. Only do that when the spec matches the API version your code runs.
- It won't overwrite an existing definition without `--force`, and it rolls back if the new file clashes with another provider's hosts or packages.

Or write one JSON file per provider under `.spakona/providers/` by hand; the file name must match its `id`:

```json
{
  "schema_version": 1,
  "id": "stripe",
  "name": "Stripe",
  "api_hosts": ["api.stripe.com"],
  "sdk_packages": ["stripe"],
  "contract_source": "https://github.com/stripe/openapi",
  "latest_spec_url": "https://raw.githubusercontent.com/stripe/openapi/master/openapi/spec3.sdk.json"
}
```

- `api_hosts`: exact hostnames, no scheme or path. Literal `fetch`/`axios` calls to these hosts are labelled with this provider.
- `sdk_packages` (optional): exact npm package names. Imports of these packages are reported, and marked as partial coverage, because an import alone doesn't show which endpoints are called.
- `latest_spec_url` (optional): `https://` URL of the provider's current published OpenAPI document. `check` pulls it when you don't pass `--latest`.
- `contract_source` and `notes` (optional): free text for your team.

A definition never claims that spakona covers the provider's endpoints or understands its versioning. [`examples/providers/stripe.json`](examples/providers/stripe.json) is the worked example.

## Stripe SDK calls

Stripe is the one SDK spakona follows. It finds calls such as `stripe.checkout.sessions.create(...)` on values it knows are Stripe clients:

- clients created with `new Stripe(...)` in the same file, including class fields (`this.stripe = new Stripe(...)`);
- clients imported from another module that creates them, through relative paths, path aliases such as `@/lib/stripe`, workspace packages and `export *` barrels;
- clients returned by an exported factory such as `getStripe()`;
- values annotated with the `Stripe` type, such as `private readonly stripe: Stripe`.

The scan records the call (`checkout.sessions.create`). `check` turns it into an HTTP method and path using the Stripe OpenAPI file you compare, when that file carries Stripe's SDK metadata (`x-stripeOperations`, present in Stripe's `openapi.spec3.sdk.json`). Use that file for Stripe baselines. Without it, only `customers.retrieve` is mapped. Methods that `stripe-node` names differently from the spec (`invoices.retrieveUpcoming`, `customers.createTaxId`) are mapped from a built-in table. Clients passed in through dependency injection or untyped options are not found; `check` reports how many SDK calls it mapped and how many it could not.

### Webhooks

Stripe sends webhook payloads in the API version set on the webhook endpoint, which can differ from the version your code is written for. Tell spakona the endpoint's version (Stripe Dashboard, on the endpoint) and `check` also reports payload fields your code reads that Stripe doesn't send in that version:

```bash
spakona init stripe --webhook-version 2024-06-20    # saved with the baseline
spakona check --name stripe --webhook-version 2024-06-20    # or for one run
```

If your code creates the endpoint with a literal `api_version`, spakona uses that. Otherwise the report says the version is unknown. It never calls Stripe to look it up. It finds reads on `event.data.object` inside `case 'invoice.paid':` or `if (event.type === 'invoice.paid')`, on values cast to a Stripe type, and in functions with a Stripe-typed parameter that are handed the payload. It doesn't follow payloads typed as `any` or with your own types.

`spakona providers --repo PATH` lists what a repository defines.

## Where state lives

Everything spakona writes about your code stays inside the scanned repository's `.spakona/` folder (its [telemetry setting](#telemetry) is the one file it keeps elsewhere):

- `.spakona/providers/`: your provider definitions. Commit these.
- `.spakona/inventory.json`: the reviewed scan, saved by `save-inventory --scan-id ID`. It is reported as stale if the code changes afterwards.
- `.spakona/baselines/`: named baselines. Commit these too. A baseline saved from an `https://` URL stores only the URL and the document's sha256, a few hundred bytes; `check` pulls the document again (cached under `.spakona/cache/`) and refuses it if the hash changed, so use a URL pinned to a tag or commit. A baseline saved from a local file embeds the spec, compacted to what the comparison needs (descriptions and examples dropped), because the file may change later; it keeps the file's path relative to the repository, or only its name when the file is outside. `baseline --embed` embeds a URL spec too. An embedded spec may be sensitive.

A typical ignore rule that keeps providers shared and everything else local:

```gitignore
.spakona/*
!.spakona/providers/
!.spakona/baselines/
```

## Using it in CI

`spakona check ... --fail-on-match` exits with code 2 when a supported breaking change matches a call site it found. `--fail-on-deprecation` does the same for deprecations, and `--fail-on-additive` for additive changes on fields the code reads. Exit code 1 means an input or source error. Exit code 0 doesn't prove the new API is compatible.

What doesn't fail CI, though it's still listed in the report:

- findings labelled `endpoint_match_field_not_read`;
- nested findings (`a.b[].c`), unless you add `--fail-on-nested`. spakona tracks which top-level fields your code reads, not nested ones, so a nested match only says you call the endpoint.
- findings labelled `endpoint_match_field_not_named`, unless you add `--fail-on-unnamed`: the call's result is passed on whole (returned, stored, handed to another function), and no code in the repository names the removed field.

The text report lists these in their own "Held back, not gating" sections, never under `BREAKING`, and ends with a `CI:` line. With `--json`, the report's `ci` block lists the finding ids that failed the run and the ids held back (`held_back`, counted in `nested_held_back` and `unnamed_held_back`). Use `--json` in scripts; the text layout may change.

### GitHub Action

[getspakona/spakona-action](https://github.com/getspakona/spakona-action) runs `spakona check` in a GitHub workflow. Commit `.spakona/providers/` and `.spakona/baselines/` first (the provider needs a `latest_spec_url`, and a URL baseline must be pinned to a tag or commit), then add one step after checkout:

```yaml
      - uses: getspakona/spakona-action@v1
        with:
          baseline: stripe
```

Each run pulls the provider's current published OpenAPI document, writes the report to the job summary, annotates the lines it names, and fails the job with exit code 2 when a supported breaking change matches a call site, or 1 on an input or source error. The same rules as above decide what fails. Setup, inputs, outputs and a complete workflow: [spakona-action README](https://github.com/getspakona/spakona-action#readme).

## Agent skill

[`skills/spakona/SKILL.md`](skills/spakona/SKILL.md) teaches a coding agent when to run the check (before a Stripe version bump, or on a pull request that makes one), how to read the JSON report, and what to tell you. It uses the CLI, so there is no server to connect.

Paste this into Claude Code or Cursor (now Grok Build), in the repository you want to check. It needs [`uv`](https://docs.astral.sh/uv/) or Python 3.11+.

```text
Set up the spakona skill in this repository, then run its first check.

1. Use curl -fsSL to save
   https://raw.githubusercontent.com/getspakona/spakona/main/skills/spakona/SKILL.md
   unchanged. Claude Code: .claude/skills/spakona/SKILL.md
   Cursor or Grok Build: .cursor/skills/spakona/SKILL.md
2. Read the saved file and follow its "First-time setup". You may create files
   under .spakona/. If you can't tell which Stripe API version this code runs,
   stop and ask me.
3. Run the check and report the result the way the file describes.

Don't edit my code, commit, or install anything else without asking.
```

To add the skill without running a check: `npx skills add getspakona/spakona --skill spakona`.

## MCP server

spakona ships a local MCP server, so a coding agent can scan the repository it's working in and check a provider's spec change without leaving the chat. It runs on your machine over stdio and sends none of your code anywhere ([usage data](#telemetry) is separate). Each server process is confined to one repository root.

The commands below use [`uvx`](https://docs.astral.sh/uv/), which fetches spakona and a suitable Python on first run. Without uv, run `pip install spakona` (Python 3.11+) and use `spakona-mcp` as the command instead of `uvx --from spakona spakona-mcp`.

**Claude Code** (run in the repository):

```bash
claude mcp add spakona -- uvx --from spakona spakona-mcp --root "$PWD"
```

**Codex CLI** (run in the repository):

```bash
codex mcp add spakona -- uvx --from spakona spakona-mcp --root "$PWD"
```

**Cursor**: add to `.cursor/mcp.json` in the repository:

```json
{
  "mcpServers": {
    "spakona": {
      "command": "uvx",
      "args": ["--from", "spakona", "spakona-mcp", "--root", "${workspaceFolder}"]
    }
  }
}
```

**VS Code (Copilot agent mode)**: add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "spakona": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "spakona", "spakona-mcp", "--root", "${workspaceFolder}"]
    }
  }
}
```

**Claude Desktop, Windsurf and other hosts** that don't start servers inside your project: use the `mcpServers` block above with an absolute path in place of `${workspaceFolder}`. If the host can't find `uvx`, give its full path (`which uvx`).

Then ask your agent:

```text
Use the spakona MCP server to check this repository against upstream API changes.
Follow https://github.com/getspakona/spakona/blob/main/AGENTS.md: scan the repo,
find the provider SDK and the API version the code is pinned to, ask me before
saving a provider definition or baseline, then run check_changes and list only
the findings that touch our code, with file and line. Don't edit code yet.
```

Tools: `list_providers`, `scan_dependencies`, `save_inventory`, `setup_stripe`, `init_provider`, `save_baseline`, `check_changes`, `explain_change`. File paths given to the server are confined to `--root`; without `--root` it uses the directory the host starts it in, and refuses to start in your home folder or `/`. `https://` spec URLs are fetched under the same rules as the CLI. It writes only when `save_inventory`, `setup_stripe`, `init_provider` or `save_baseline` is called. It cannot overwrite a provider definition or replace an existing baseline; use the CLI's `init --force` or `baseline --replace` (which archives the previous record first). `spakona mcp` is the same server as `spakona-mcp`.

[`AGENTS.md`](AGENTS.md) tells a coding agent how to set spakona up in a repository and how to read its results.

<!-- mcp-name: io.github.getspakona/spakona -->

## What the results mean

Breaking change rules (`severity: potential_breaking`): removed operation, newly required parameter, newly required request property, and removed or retyped response property, at the top level and down to three levels below it (`items.data[].price`).

Additive change rules (`severity: additive`): a response property gains enum values, or can now be null. Spec-wise these aren't breaking, but a `switch` or an exhaustive type on that field can fall through. Providers add these constantly, so they're listed only where the code reads the field; `coverage.additive_hidden` counts the rest and `--include-unread-additive` shows them.

Deprecation rules flag what is about to change: an operation, parameter, request property or top-level response property that the newer spec marks `deprecated: true` and the older one did not. Deprecations are reported with `severity: deprecation`, separately from breaking changes. Add `--include-existing-deprecations` to also list items that were already deprecated in the baseline. These rules only see what providers mark in their specs; many announce deprecations only in changelogs.

- `inferred_field_use_version_unknown`: the code reads the changed field from the call's result (a Stripe SDK call, a literal `fetch` followed by a local `response.json()`, or a literal `axios` call's `data`). The data flow and your deployed API version still need review.
- `endpoint_match_version_unknown`: the changed endpoint matches a call site, but use of the changed field and the API version are unverified.
- `endpoint_match_field_not_read`: the changed endpoint matches, but every matching call's result is assigned and read only through fields spakona can list, and the changed field isn't one of them. This works for Stripe SDK calls and literal `fetch`/`axios` calls. These don't trip `--fail-on-match`. A call whose result is thrown away (`await stripe.subscriptions.update(...);`) reads nothing, and checks like `if (!sub)` or `typeof sub` aren't reads. If a result is returned, passed to another function, spread or reassigned, spakona can't tell, and the finding stays `endpoint_match_version_unknown`; the reference's `result_use` is then `unknown` with a `result_use_reason`, and the text report marks the call "field use unknown, flagged to be safe".
- `endpoint_match_field_not_named`: as above, a matching call's result is passed on whole, but no code in the repository names the removed field: not as `x.field`, `x["field"]` or `{ field }` in TypeScript/JavaScript (comments excluded), and not as a word in template, SQL, Prisma, GraphQL or server-language files. Code outside the repository (another service, a separate frontend) or code that walks an object's keys could still read it, so these are listed under "Held back" and fail CI only with `--fail-on-unnamed`.
- Stripe-typed values: a value typed as a Stripe object (`event.data.object as Stripe.Invoice`, a parameter `sub: Stripe.Subscription`, an array `Stripe.Subscription[]` read through `.filter`/`.map`/`for…of`) is matched by type, not endpoint. Reading a property the newer spec removes from that object is a finding with method `TYPE` and path `Stripe.Invoice`, rule `object_property_removed`, applicability `inferred_field_use_version_unknown`. This is how webhook payload reads are seen. Webhook payloads use the API version set on the webhook endpoint in Stripe, not the SDK's `apiVersion`.
- `endpoint_match_method_and_version_unknown`: a literal URL matches, but the HTTP method wasn't resolved.
- `not_matched_in_supported_scan`: no supported call matched, and the scan found nothing it couldn't read. This doesn't prove the API is unused.
- `unknown`: the spec hosts or the scan coverage aren't enough to decide.
- Nested findings (`a.b[].c`) never get `inferred_field_use_*`: only top-level field reads are tracked, so reading `data` says nothing about `data[].discount.coupon`.
- `no_supported_breaking_changes_detected`: no rule fired. This doesn't mean the new API behaves the same.

## Limits

- TypeScript only (`.ts`, `.tsx`, `.mts`, `.cts`).
- Recognised calls: literal `fetch`/`axios` URLs, imports of SDK packages you define, and Stripe SDK calls as described above. Dynamic URLs, wrappers and custom base URLs are reported as unresolved, not as safe.
- OpenAPI 3.x JSON or YAML with internal `$ref` only. No external references, YAML anchors, GraphQL or gRPC.
- Response properties are compared to three levels below the top, through `$ref`, `allOf`, `anyOf` and `oneOf`, stopping at reference cycles. A property counts as removed only when no variant of the new response has it; if a variant can't be listed (a free-form object), removals under it aren't reported. When every property under one parent disappears, or more than three siblings do, that's one finding, not one per property.
- Becoming nullable is an additive change, not a type change. Narrowing `number` to `integer` isn't reported. An id that becomes expandable to an object (marked with `x-expansionResources`, as Stripe does) isn't reported as a type change, because the object only comes back when you ask for it.
- Behaviour and runtime responses are not checked.
- API version applicability isn't evaluated. A monorepo with services pinned to different Stripe versions is compared from the one baseline you choose.
- Reads that cross a service boundary (a backend returns a Stripe object as JSON and a frontend reads it) are only seen if the frontend types the value as a Stripe object; otherwise the field-name check above is the only link.

## Telemetry

spakona sends anonymous usage data so we can see what works and what breaks. It never sends code, file paths, repository or provider names, spec URLs, spec contents or error messages. [Every event and property is listed here](https://spakona.dev/telemetry), and the code is one file: [`spakona/telemetry.py`](spakona/telemetry.py).

- **What:** when a `check` starts, finishes or fails (duration, number of breaking changes, number of files, error code), and which MCP tool was called (never its arguments or results). Each event has your OS, Python and spakona versions and a random ID.
- **First run:** it gives a notice and sends nothing. The CLI prints it; the MCP server puts it in its first tool result and asks your agent to pass it on.
- **Never sent** in CI (so not by the GitHub Action) or with `--offline`.

To turn it off:

```bash
spakona telemetry disable          # permanently, on this machine; also deletes the random ID
export SPAKONA_NO_TELEMETRY=1      # or with an environment variable; DO_NOT_TRACK=1 works too
spakona check --no-telemetry ...   # for one run
```

`spakona telemetry status` shows the current setting. `SPAKONA_TELEMETRY_DEBUG=1` prints each event instead of sending it. The setting and the ID are in `~/.config/spakona/telemetry.json`. Powered by [PostHog](https://posthog.com).

## Development

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

The tests cover the change, additive and deprecation rules, composed schemas, spec pulling, `init`, provider definitions, baseline safety, path confinement, CLI/MCP parity, naming, and a small hand-labelled corpus of call-site decisions built on [provider excerpt fixtures](tests/fixtures/README.md). That corpus is a regression check, not a measure of real-world accuracy.

## Licence

Elastic License 2.0 (ELv2). Copyright 2026 Varun Khanna. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The answers below are a plain-English summary; the LICENSE file is what governs.

**Can I use it at work, or for commercial projects?** Yes. You can use, copy and run spakona for any purpose, including commercial, at no cost.

**Can I run it in CI?** Yes, in your own pipelines, including on your company's private repositories. Running spakona on your own code isn't offering it as a service.

**Can I fork or modify it?** Yes. You can change it and share your changes. Anyone you give a copy to must also get the ELv2 terms, modified copies must say prominently that you changed them, and you can't remove the licence or copyright notices.

**What isn't allowed?** Offering spakona to third parties as a hosted or managed service that gives them access to a substantial part of its features. ELv2 also forbids getting around licence-key functionality; spakona has none today.

**Why ELv2 and not MIT or Apache-2.0?** ELv2 isn't an OSI-approved licence, which is why spakona is described as source-available. It keeps the code free to read, run, change and use commercially, while stopping anyone from selling spakona itself as their own hosted service.
