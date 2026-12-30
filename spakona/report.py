"""Human-readable `check` report.

A clean result must never read as "safe": the report always says what was scanned, what was
skipped or left unresolved, and says outright when no call to the provider was seen at all.
"""

from __future__ import annotations

import re
from collections import Counter

QUIET = ("endpoint_match_field_not_read",)
NOT_NAMED = "endpoint_match_field_not_named"
SEVERITY_LABEL = {"potential_breaking": "BREAKING", "deprecation": "DEPRECATED", "additive": "ADDITIVE"}
SEVERITY_ORDER = {"potential_breaking": 0, "deprecation": 1, "additive": 2}
UNRESOLVED_LABEL = {"templated_http_url": ("templated URL", None), "possible_dynamic_http_call": ("file with dynamic fetch/axios", "files with dynamic fetch/axios"),
                    "unreadable_or_oversized": ("unreadable or oversized file", None)}
MAX_REFS = 5
FIELD_RULES = ("response_property_", "nested_response_property_", "response_enum_value_added", "object_property_")
USE_REASON = {"not_bound": "result isn't assigned to a variable", "response_passed_on": "response is passed on or returned",
              "passed_on": "result is passed on, stored or returned", "reassigned": "variable is reassigned", "spread": "result is spread",
              "body_not_json": "body isn't read with .json()", "body_passed_on": "parsed body is passed on or returned",
              "scope_too_long": "function too long to follow", "promise_chain": ".then() chains aren't followed"}


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (plural or word + 's')}"


def _provider_calls(result: dict) -> list[dict]:
    """Calls the scan recognised for this baseline's provider: by provider id, else by the specs' server hosts."""
    provider = (result.get("baseline") or {}).get("provider")
    hosts = set((result.get("source") or {}).get("server_hosts", []))
    calls = []
    for ref in (result.get("inventory") or {}).get("references", []):
        if ref.get("kind") not in {"literal_http", "sdk_endpoint_call"}:
            continue
        if (provider and ref.get("provider") == provider) or ref.get("host") in hosts:
            calls.append(ref)
    return calls


def render_check(result: dict) -> str:
    baseline, latest, inventory = result.get("baseline") or {}, result.get("latest") or {}, result.get("inventory") or {}
    coverage = result.get("coverage") or {}
    findings = result.get("findings", [])
    latest_name = latest.get("info_version") or latest.get("url") or latest.get("source") or "latest spec"
    header = f"Baseline \"{baseline.get('name')}\" → latest {latest_name}"
    lines = [f"{baseline['provider']}: {header[0].lower()}{header[1:]}" if baseline.get("provider") else header, ""]

    calls = _provider_calls(result)
    provider = baseline.get("provider")
    hosts = (result.get("source") or {}).get("server_hosts", [])
    target = "" if provider else (" to " + ", ".join(hosts[:3]) if hosts else " to this API")

    def who(n: int | None = None) -> str:
        noun = "call" if n == 1 else "calls"
        return f"{'No' if n is None else f'{n:,}'} {provider + ' ' if provider else ''}{noun}{target}"
    matched = [f for f in findings if f["references"] and not f["applicability"].startswith(QUIET)]
    held = _held_back(result, matched)
    matched = [f for f in matched if f["id"] not in held]
    held_findings = [f for f in findings if f["id"] in held]
    low = [f for f in findings if f["references"] and f["applicability"].startswith(QUIET)]
    unmatched = [f for f in findings if not f["references"]]
    total = len(findings)

    held_nested = [f for f in held_findings if f["applicability"] != NOT_NAMED]
    held_unnamed = [f for f in held_findings if f["applicability"] == NOT_NAMED]
    held_parts = []
    if held_nested:
        held_parts.append(f"{_plural(len(held_nested), 'nested change')}")
    if held_unnamed:
        held_parts.append(f"{_plural(len(held_unnamed), 'removed field')} no code here names")
    held_note = (f" {' and '.join(held_parts)} on endpoints you call {'is' if len(held_findings) == 1 else 'are'} held back, not gating (below)."
                 if held_findings else "")
    if not calls:
        lines.append(f"  {who()} recognised, so this result says nothing about your code.")
    elif matched or held_findings:
        if matched:
            kinds = Counter(f["severity"] for f in matched)
            parts = ", ".join(f"{kinds[s]} {SEVERITY_LABEL[s].lower()}" for s in sorted(kinds, key=SEVERITY_ORDER.get))
            verb = "touches" if len(matched) == 1 else "touch"
            lines.append(f"  {len(matched)} of {_plural(total, 'contract change')} {verb} your code ({parts}).")
        else:
            lines.append(f"  0 of {_plural(total, 'contract change')} touch fields your code is seen reading.")
        if held_note:
            lines.append(" " + held_note)
    elif not total:
        lines.append("  No supported contract changes between the baseline and the latest spec.")
    elif not matched:
        lines.append(f"  0 of {_plural(total, 'contract change')} touch calls spakona can see.")
        wrapped = ((inventory.get("possible_wrapper_calls") or {}).get("count") or 0)
        if wrapped > len(calls):
            lines.append(f"  But it sees only {_plural(len(calls), 'call')} to this API, and ~{wrapped:,} HTTP calls here go through wrappers it doesn't follow.")
    lines.append("")

    for f in sorted(matched, key=_order):
        lines.extend(_finding_lines(f, SEVERITY_LABEL.get(f["severity"], f["severity"]), baseline.get("name")))
    if matched:
        lines.append("")
    if held_unnamed:
        lines.append("Held back, not gating: removed fields on results your code passes on whole (stores, returns or hands to")
        lines.append("another function), where no code in this repo names the field. Code outside the repo, or code that walks")
        lines.append("an object's keys, could still read it. --fail-on-unnamed makes them gate CI.")
        for f in sorted(held_unnamed, key=_order):
            lines.extend(_finding_lines(f, "NOT NAMED", baseline.get("name")))
        lines.append("")
    if held_nested:
        lines.append("Held back, not gating: nested changes on endpoints you call. Spakona tracks which top-level fields")
        lines.append("you read, not nested ones, so it can't tell whether these affect you. --fail-on-nested makes them gate CI.")
        for f in sorted(held_nested, key=_order):
            lines.extend(_finding_lines(f, "NESTED", baseline.get("name")))
        lines.append("")

    sdk = coverage.get("sdk_calls") or {}
    literal = sum(ref["kind"] == "literal_http" for ref in calls)
    sdk_mapped = sum(ref["kind"] == "sdk_endpoint_call" and bool(ref.get("path")) for ref in calls)
    split = f" ({sdk_mapped} SDK, {literal} fetch/axios)" if sdk_mapped and literal else ""
    scanned = f"{_plural(inventory.get('files_scanned', 0), 'TypeScript file')} · {who(len(calls))} recognised{split}"
    if sdk.get("unmapped"):
        scanned += f" · {_plural(sdk['unmapped'], 'SDK call')} not mapped to an endpoint"
    typed = sum(ref.get("kind") == "sdk_typed_value" for ref in (inventory.get("references") or []))
    if typed:
        scanned += f" · {_plural(typed, 'Stripe-typed value')} (webhook payloads, objects passed around)"
    lines.append(f"Scanned   {scanned}")
    if sdk.get("hint"):
        lines.append(f"{'':10}{sdk['hint']}")
    lines.extend(_webhook_lines(result))
    excluded = inventory.get("excluded_dirs") or []
    if excluded:
        shown = ", ".join(f"{d['path']}/ ({_plural(d['typescript_files'], '.ts file')})" for d in excluded[:4])
        more = f", +{len(excluded) - 4} more" if len(excluded) > 4 else ""
        lines.append(f"Skipped   {shown}{more}: build output, excluded by default")
    unresolved = Counter(item["reason"] for item in inventory.get("unresolved", []))
    wrappers = inventory.get("possible_wrapper_calls") or {}
    not_seen = []
    if wrappers.get("count"):
        top = ", ".join(f"{t['call']} {t['count']:,}" for t in wrappers.get("top", [])[:3])
        not_seen.append(f"~{_plural(wrappers['count'], 'call')} through HTTP clients or wrappers ({top}{', …' if len(wrappers.get('top', [])) > 3 else ''})")
        not_seen.append("Spakona doesn't follow these, so it can't tell which ones go to this API.")
    if unresolved:
        parts = ", ".join(_plural(n, *UNRESOLVED_LABEL.get(reason, (reason, None))) for reason, n in unresolved.most_common())
        not_seen.append(f"{parts} → spakona scan --text")
    if not wrappers.get("count"):
        not_seen.append("Calls through your own HTTP wrappers or shared clients aren't seen.")
    for i, text in enumerate(not_seen):
        lines.append(f"{'Not seen' if i == 0 else '':<10}{text}")
    lines.append("")

    if calls and not matched:
        partial = "partial" if inventory.get("coverage") == "partial" else "static and bounded"
        lines.append(f"Coverage is {partial}: \"nothing found\" is not \"safe to upgrade\".")
    rest = Counter(f["severity"] for f in unmatched)
    tail = [f"{rest[s]} {SEVERITY_LABEL[s].lower()}" for s in sorted(rest, key=SEVERITY_ORDER.get)]
    if low:
        tail.append(f"{len(low)} on endpoints you call but fields you don't read")
    if coverage.get("additive_hidden"):
        tail.append(f"{coverage['additive_hidden']} additive hidden")
    if tail:
        lines.append(f"Changes that touch no seen call: {', '.join(tail)}. Full list: --json")

    ci = result.get("ci") or {}
    if ci.get("flags"):
        if ci.get("failing"):
            lines.append(f"CI: failing on {_plural(len(ci['failing']), 'finding')} ({', '.join('--' + f for f in ci['flags'])}).")
        else:
            notes = []
            if ci.get("nested_held_back"):
                notes.append(f"{ci['nested_held_back']} nested held back, listed above (--fail-on-nested)")
            if ci.get("unnamed_held_back"):
                notes.append(f"{ci['unnamed_held_back']} unnamed held back, listed above (--fail-on-unnamed)")
            held = "".join("; " + n for n in notes)
            lines.append(f"CI: passing ({', '.join('--' + f for f in ci['flags'])}){held}.")
    return "\n".join(lines).rstrip() + "\n"


def _webhook_lines(result: dict) -> list[str]:
    hooks = result.get("webhooks")
    if not hooks:
        return []
    if not hooks["payload_reads"]:
        return [f"Webhooks  Found where events are verified ({hooks['handlers'][0]['file']}:{hooks['handlers'][0]['line']}), but no payload field reads it can follow."] if hooks["handlers"] else []
    reads = _plural(hooks["payload_reads"], "place") + (" reads" if hooks["payload_reads"] == 1 else " read") + " fields from a payload"
    if not hooks["version"]:
        lines = [f"Webhooks  {reads}. Payloads use the API version set on the endpoint in Stripe, not the code's.",
                 f"{'':10}Unknown here, so not compared. Look it up in the Stripe Dashboard, then pass --webhook-version."]
        return lines + ([f"{'':10}{hooks['note']}"] if hooks.get("note") else [])
    source = f"from {hooks['version_source']}" if hooks["version_source"] != "baseline" else "saved with the baseline"
    if hooks["version"] == hooks["code_version"]:
        return [f"Webhooks  {reads}. Endpoint version {hooks['version']} ({source}) matches the code's."]
    missing = sum(f["rule"] == "webhook_property_missing" for f in result.get("findings", []))
    verdict = f"{_plural(missing, 'field')} the code reads {'is' if missing == 1 else 'are'} missing today" if missing else "no field it was seen reading is missing"
    return [f"Webhooks  {reads}. Endpoint sends {hooks['version']} ({source}), the code is written for {hooks['code_version']}: {verdict}."]


def _order(f: dict) -> tuple:
    return (SEVERITY_ORDER.get(f["severity"], 9), f["path"], f["method"])


def _held_back(result: dict, matched: list[dict]) -> set[str]:
    """Matched nested findings, and removed fields no code names on passed-on results: they never gate CI
    unless --fail-on-nested / --fail-on-unnamed, so they never sit under BREAKING either."""
    ci = result.get("ci") or {}
    flags = ci.get("flags", [])
    held = set(ci.get("held_back", []))
    if "fail-on-nested" not in flags:
        held |= {f["id"] for f in matched if f["rule"].startswith("nested_")}
    if "fail-on-unnamed" not in flags:
        held |= {f["id"] for f in matched if f["applicability"] == NOT_NAMED}
    return held


def _use_note(ref: dict, field_level: bool, held_unnamed: bool = False, field: str | None = None) -> str:
    fields = ref.get("response_fields", [])
    if field in fields:
        fields = [field] + [f for f in fields if f != field]  # the field this finding is about comes first
    reads = ", ".join(fields[:4]) + (f" +{len(fields) - 4} more" if len(fields) > 4 else "")
    typed = f"Stripe.{ref['sdk_type']} value " if ref.get("kind") == "sdk_typed_value" else ""
    if not field_level or ref.get("result_use") != "unknown":
        return f" ({typed}reads {reads})" if reads else ""
    why = USE_REASON.get(ref.get("result_use_reason"), "result isn't only read field by field")
    if held_unnamed:
        return f" ({'reads ' + reads + '; ' if reads else ''}{why})"
    return f" ({'reads ' + reads + '; ' if reads else ''}field use unknown: {why}, flagged to be safe)"


def _finding_field(f: dict) -> str | None:
    match = re.match(r"(?:Response property|Property) ([\w$]+)", f.get("detail", ""))
    return match.group(1) if match else None


def _finding_lines(f: dict, label: str, baseline_name: str | None) -> list[str]:
    lines = [f"{label:<11}{f['method']} {f['path']}  {f['detail']}"]
    field_level = f["rule"].startswith(FIELD_RULES) or f["rule"] == "response_property_became_nullable"
    refs = f["references"]
    for ref in refs[:MAX_REFS]:
        lines.append(f"{'':11}{ref['file']}:{ref['line']}{_use_note(ref, field_level, f['applicability'] == NOT_NAMED, _finding_field(f))}")
    if len(refs) > MAX_REFS:
        lines.append(f"{'':11}+{len(refs) - MAX_REFS} more")
    lines.append(f"{'':11}→ spakona explain --name {baseline_name} --finding-id {f['id']}")
    return lines
