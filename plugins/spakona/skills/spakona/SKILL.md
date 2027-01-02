---
name: spakona
description: Check which TypeScript call sites a Stripe API version change would hit, using the spakona CLI. Use before bumping the stripe npm package or an apiVersion, when reviewing a Dependabot or Renovate PR that does, when moving a webhook endpoint to a newer API version, or when the user asks what a Stripe upgrade will break. Not for writing new Stripe code, and not for repositories without TypeScript.
---

# spakona

spakona compares two versions of the OpenAPI document Stripe publishes and lists the changes that reach calls it can find in this repository. It reads code and never runs it, so every finding is a potential break and an empty result is not a clean bill of health.

This skill needs the `spakona` command, 0.1.3 or later. Check with `spakona check --help`: it must list `--fail-on-unnamed`, which older versions don't have. If the command or that flag is missing, stop and ask the user to install it as the [plugin README](${CLAUDE_PLUGIN_ROOT}/README.md) describes. Don't install it for them.

## When to run it

- Before changing the `stripe` version in `package.json` or an `apiVersion` string. Run it first, then edit.
- On a pull request that makes either change.
- Again after fixing findings, with the same command, to confirm they are gone.

Skip it when the API version isn't changing.

## First-time setup

Skip this if `.spakona/baselines/stripe.json` exists. Setup writes two small files under `.spakona/`. If the user hasn't already agreed to that, ask.

1. **Find the version the code runs today.** Look for `apiVersion` in `new Stripe(...)`. If it isn't set, `stripe` 12 and later uses the version built into the installed package; older packages use the Stripe account's default, which only the user can look up.
2. **Find the matching Stripe spec tag.** Stripe publishes it for each SDK release:
   ```bash
   curl -fsS https://raw.githubusercontent.com/stripe/stripe-node/v<installed stripe version>/OPENAPI_VERSION
   ```
   If `apiVersion` in the code differs from that SDK's own version, use the tag from a stripe-node release whose [changelog](https://github.com/stripe/stripe-node/blob/master/CHANGELOG.md) pins the code's version.
3. **Save the provider and the baseline:**
   ```bash
   spakona init --repo . --id stripe --sdk-package stripe \
     --spec https://raw.githubusercontent.com/stripe/openapi/master/openapi/spec3.sdk.json
   spakona baseline --repo . --name stripe --provider stripe \
     --spec https://raw.githubusercontent.com/stripe/openapi/<tag>/openapi/spec3.sdk.json
   ```
4. **Check the baseline.** `info_version` in `.spakona/baselines/stripe.json` must equal the version from step 1. If it doesn't, or you couldn't find the version, stop and ask. A wrong baseline reports changes this code never went through.

Never use `baseline --replace` or `init --force` without asking. This skill covers Stripe only.

## Run the check

```bash
report=$(mktemp)
spakona check --repo . --name stripe --fail-on-match --json > "$report"; echo "exit $?"
```

This compares against the newest Stripe spec. If the user is moving to a specific SDK version, get its tag as in step 2 and add `--latest https://raw.githubusercontent.com/stripe/openapi/<target tag>/openapi/spec3.sdk.json`.

Exit 0 means nothing gated, 2 means at least one finding matches code, 1 means the check itself failed. On 1, report the error and draw no conclusion about the code.

## Read the JSON

The report is often over 200 KB, so don't print it whole. This keeps the parts that matter:

```bash
node -e '
const r = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8")), i = r.inventory;
const why = new Map([...r.ci.failing.map(x => [x, "failing"]), ...r.ci.held_back.map(x => [x, "held_back"])]);
const calls = i.references.filter(x => ["sdk_endpoint_call", "literal_http"].includes(x.kind) && x.provider === r.baseline.provider);
console.log(JSON.stringify({
  from: r.baseline.source, to: r.latest.info_version || r.latest.source,
  findings: r.findings.filter(f => why.has(f.id)).map(f => ({
    id: f.id, gate: why.get(f.id), change: `${f.method} ${f.path}: ${f.detail}`, applicability: f.applicability,
    at: f.references.map(x => `${x.file}:${x.line} ${x.result_use || ""} [${(x.response_fields || []).join(", ")}]`) })),
  seen: { files: i.files_scanned, calls: calls.length, stripe_typed_values: i.references.filter(x => x.kind === "sdk_typed_value").length },
  not_seen: { unmapped_sdk_calls: r.coverage.sdk_calls?.unmapped, unresolved: i.unresolved.length, wrapper_calls: i.possible_wrapper_calls.count },
}, null, 1));' "$report"
```

- **`gate: failing`**: act on these. `inferred_field_use_*` means the code reads the changed field. `endpoint_match_*` means it calls the endpoint, but spakona can't tell whether it uses the field.
- **`gate: held_back`**: spakona couldn't confirm a use. Either the change is nested deeper than it tracks, or the result is passed on whole and nothing in the repo names the field. Search the code for the field before you mention one.
- **`at`** lists every call to that endpoint, not only the affected ones. The affected lines are those whose brackets contain the changed field, or that say `unknown`.
- **`change` starting with `TYPE Stripe.…`** is a read on a Stripe-typed value, usually a webhook payload. Those follow the version set on the webhook endpoint in Stripe, not the SDK's.
- **Don't quote the top-level `summary`.** Its "match code" count includes endpoints the code calls without reading the changed field.

Open each affected line before reporting it, and where it says `unknown`, follow the result to see whether the field is read. For one finding in detail: `spakona explain --repo . --name stripe --finding-id <id>`, with the same `--latest` if you used one.

## Tell the user

1. The answer in one sentence: how many changes reach their code, and between which two versions.
2. Each failing finding: file and line, what changed, and whether the code reads the field or only calls the endpoint.
3. Held-back findings only if your search found a real use. Otherwise give the count.
4. What wasn't seen: unmapped SDK calls, unresolved URLs and wrapper calls. Add that spakona doesn't check for request parameters Stripe has removed, so those need the Stripe changelog.
5. The next step. Offer to fix; don't edit until they agree. Take the replacement field from the Stripe changelog, not from memory.

Wording:

- Say "potential break" or "likely affected". Don't say "confirmed" unless a test showed it.
- With no findings, say "spakona found no affected calls among the N it recognised". Don't say "safe to upgrade" or "compatible".
- If `seen.calls` and `seen.stripe_typed_values` are both 0, say the check says nothing about this code, and why.

Example:

> Going from 2025-02-24.acacia to 2026-12-16.endive, one change is likely to break your code. `src/billing.ts:6` reads `current_period_end` from a subscription, and the newer version removes it there. spakona recognised 1 Stripe call in 1 file; calls through your own wrappers aren't covered. Want me to look up the replacement and fix it?
