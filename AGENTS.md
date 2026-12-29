# Using spakona from a coding agent

Instructions for an AI coding agent asked to check a TypeScript repository for upstream API changes with spakona. People can read it too.

For Stripe upgrades there is a shorter [agent skill](skills/spakona/SKILL.md) that says when to run the check and what to tell the user. This file is the full reference.

## What spakona answers

Given a TypeScript repository and two OpenAPI documents for an API it calls, spakona lists the supported contract changes between them and the call sites they touch. Every finding is a **potential** break: spakona never runs code, never calls the provider's API, and can't see which API version runs in production. Don't report a finding as confirmed, and don't report "no findings" as "compatible".

## Setup in the user's repository

**For Stripe**, one command does steps 1 to 4: `spakona init stripe` (over MCP, `setup_stripe`, then `check_changes` with name `stripe`). If it stops because the API version is unclear, show the user its message and pass their answer as `--api-version`; don't pick one yourself. If the code handles webhooks, ask which API version the webhook endpoint uses in the Stripe Dashboard and pass it as `--webhook-version`. For other APIs:

1. **Find the provider.** Look for the SDK in `package.json` (e.g. `stripe`) or the API host in `fetch`/`axios` calls.
2. **Create a provider definition**, from the provider's published OpenAPI document:
   ```bash
   spakona init --spec https://example.com/openapi.json --sdk-package <npm package>
   ```
   Over MCP: `init_provider` with `spec` (a path inside the repository or an `https://` URL) and `sdk_packages`.
   This writes `.spakona/providers/<id>.json`. Hosts come from the spec's `servers`; SDK package names can't be read from a spec, so pass them. Check the warnings in the result.
3. **Save a baseline from the spec for the API version the code is pinned to**, not today's spec:
   ```bash
   spakona baseline --name <id> --provider <id> --spec <spec URL or file for the pinned version>
   ```
   Prefer a URL pinned to a tag or commit (for Stripe, `https://raw.githubusercontent.com/stripe/openapi/<tag>/openapi/spec3.sdk.json`): the baseline then stores only the URL and its sha256. A local file is embedded.
   Look for the pinned version in the SDK constructor (`apiVersion: '2025-05-28.basil'` for Stripe), version headers, or the SDK's own default. For Stripe, the tag for an SDK release is in `https://raw.githubusercontent.com/stripe/stripe-node/v<version>/OPENAPI_VERSION`. If you can't find it, say so and ask the user; a baseline from the wrong version mostly produces changes the code never saw.
4. **Run the check.** With `latest_spec_url` set, `check` pulls the provider's current spec:
   ```bash
   spakona check --name <id> --fail-on-match --json
   ```

Don't write provider definitions or baselines the user didn't ask for, and don't replace an existing baseline (`baseline --replace`) without asking. MCP can't replace baselines or overwrite provider definitions.

## Reading the result

Run `check` with `--json`: without it you get a short human summary, not the fields below. Over MCP, `check_changes` always returns the full report.

- With `--fail-on-match`, `ci.failing` and `ci.held_back` list the finding ids that matter. Start there. The `ci` block comes from the CLI only, not from MCP.
- `summary` counts findings, and how many match code. That count includes endpoints the code calls without reading the changed field, so don't quote it as the number of breaks.
- Each finding has `severity` (`potential_breaking`, `additive`, `deprecation`), `applicability` and `references` (file and line of each matching call).
- Applicability, strongest first:
  - `inferred_field_use_*`: the code reads the changed top-level field.
  - `endpoint_match_*`: the code calls the endpoint; use of the field is unknown.
  - `endpoint_match_field_not_read`: the code calls the endpoint, and every result is read only through fields spakona can list, none of them this one. Low priority; doesn't fail CI.
  - `endpoint_match_field_not_named`: the result is passed on whole and no code in the repo names the field. Doesn't fail CI unless `--fail-on-unnamed`; still say it's unconfirmed, since code outside the repo could read it.
  - `not_matched_in_supported_scan`: no recognized call, which is not proof of no use. Check `unresolved` in the scan for dynamic URLs and wrappers.
- Findings with method `TYPE` (path like `Stripe.Invoice`) come from reads on values typed as a Stripe object, such as webhook payloads. Webhook payloads follow the webhook endpoint's API version, not the SDK's.
- Findings with method `WEBHOOK` mean the endpoint's version doesn't send a field the code reads. If the version given is right, that read is already `undefined`; no upgrade is needed to trigger it. `webhooks.version` is null when the endpoint's version isn't known, and then nothing was compared.
- Nested findings (`a.b[].c`) only match at endpoint level: spakona tracks top-level field reads, not nested ones. They don't fail CI unless `--fail-on-nested` is set, but check them by hand when the code reads that path.
- Additive changes (new enum values, newly nullable) are listed only where the code reads the field. `coverage.additive_hidden` says how many were left out; `--include-unread-additive` shows them.

## Before changing code

Use `spakona explain --name <id> --finding-id <id>` for one finding. Re-read the provider's own changelog or migration guide for the replacement before editing. Make the smallest change, run the project's tests, and tell the user what you verified and what you didn't.

## Telemetry

spakona sends anonymous usage data after its first run (never code, paths or names; see https://spakona.dev/telemetry). If a first run prints the telemetry notice, or a tool result has a `telemetry_notice` field, tell the user what it says. Don't turn telemetry on or off without asking.

## Limits to state plainly

TypeScript only. OpenAPI 3.x with internal `$ref`s only. Literal `fetch`/`axios` URLs and mapped SDK calls (Stripe today); dynamic URLs, wrappers and shared clients stay unresolved. No behaviour or runtime checks. API versions aren't evaluated: the baseline you choose stands in for the version the code runs.
