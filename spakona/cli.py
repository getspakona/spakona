"""Command-line entry point for the local engine."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import telemetry
from .report import render_check
from .core import SpakonaError, check_changes, explain_change, init_provider, list_providers, save_baseline, save_inventory, scan_repository
from .stripe_setup import setup_stripe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spakona", description="Local API dependency inventory and OpenAPI change impact analysis")
    no_telemetry = {"action": "store_true", "default": argparse.SUPPRESS, "help": "Send no anonymous usage data for this run (see spakona telemetry status)"}
    parser.add_argument("--no-telemetry", **no_telemetry)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("mcp", help="Run the MCP server over stdio (same as spakona-mcp; see spakona mcp --help)", add_help=False)
    scan = sub.add_parser("scan", help="Inspect supported TypeScript usage")
    scan.add_argument("--repo", type=Path, default=Path.cwd())
    scan.add_argument("--text", action="store_true", help="Show a concise human-readable dependency list")
    init = sub.add_parser("init", help="Set up a provider: `init stripe` does everything, or pass --spec for any other OpenAPI file or URL")
    init.add_argument("preset", nargs="?", choices=["stripe"], help="stripe: find the API version this repo runs, save its baseline, and run the first check")
    init.add_argument("--api-version", help="With stripe: the API version the code runs, e.g. 2025-02-24.acacia (default: read from the code, else the SDK's default)")
    init.add_argument("--webhook-version", help="With stripe: the API version set on your webhook endpoint in Stripe; check then compares webhook payloads too")
    init.add_argument("--no-check", action="store_true", help="With stripe: only set up, don't run the first check")
    init.add_argument("--json", action="store_true", help="With stripe: print the setup record as JSON and don't run the check")
    init.add_argument("--repo", type=Path, default=Path.cwd())
    init.add_argument("--spec", help="OpenAPI file path or https:// URL (not needed with stripe)")
    init.add_argument("--id", help="Provider id (default: from the spec title)")
    init.add_argument("--name", help="Display name (default: the spec title)")
    init.add_argument("--sdk-package", action="append", default=[], help="npm package of the provider's SDK, e.g. stripe (repeatable)")
    init.add_argument("--latest-url", help="https:// URL of the provider's current spec (default: --spec when it's a URL)")
    init.add_argument("--baseline", metavar="NAME", help="Also save --spec as a baseline with this name")
    init.add_argument("--force", action="store_true", help="Overwrite an existing definition")
    init.add_argument("--offline", action="store_true")
    providers = sub.add_parser("providers", help="Show this repository's provider definitions (.spakona/providers)")
    providers.add_argument("--repo", type=Path, default=Path.cwd())
    providers.add_argument("--json", action="store_true", help="Show full machine-readable records")
    inventory = sub.add_parser("save-inventory", help="Confirm an inspected scan by its scan ID")
    inventory.add_argument("--repo", type=Path, default=Path.cwd())
    inventory.add_argument("--scan-id", required=True)
    baseline = sub.add_parser("baseline", help="Save an explicitly selected OpenAPI baseline")
    baseline.add_argument("--repo", type=Path, default=Path.cwd())
    baseline.add_argument("--name", required=True)
    baseline.add_argument("--spec", required=True, help="OpenAPI file path or https:// URL (e.g. the spec for the API version you're pinned to)")
    baseline.add_argument("--provider", help="Provider id this baseline tracks; check then pulls that provider's latest_spec_url by default")
    baseline.add_argument("--offline", action="store_true", help="Use the cached copy of a --spec URL; no network")
    baseline.add_argument("--replace", action="store_true", help="Advance baseline after archiving the prior one")
    baseline.add_argument("--embed", action="store_true", help="Embed a URL spec in the baseline instead of storing the URL and its sha256 (local files are always embedded)")
    check = sub.add_parser("check", help="Compare latest OpenAPI to an existing baseline")
    check.add_argument("--repo", type=Path, default=Path.cwd())
    check.add_argument("--name", required=True)
    check.add_argument("--latest", help="OpenAPI file path or https:// URL; default: the provider's latest_spec_url, pulled fresh")
    check.add_argument("--provider", help="Provider id whose latest_spec_url to pull (default: the one saved with the baseline)")
    check.add_argument("--offline", action="store_true", help="Use the last pulled copy; no network")
    check.add_argument("--fail-on-match", action="store_true", help="Exit 2 when a supported breaking change matches a call site")
    check.add_argument("--fail-on-deprecation", action="store_true", help="Exit 2 when a deprecation matches a call site")
    check.add_argument("--fail-on-additive", action="store_true", help="Exit 2 when an additive change (new enum value, newly nullable) matches a call site")
    check.add_argument("--fail-on-nested", action="store_true", help="With --fail-on-match, also fail on nested matches (a.b[].c); off by default because nested field reads aren't tracked")
    check.add_argument("--fail-on-unnamed", action="store_true", help="With --fail-on-match, also fail on removed fields that no code in the repo names, where the result is passed on whole; off by default")
    check.add_argument("--include-unread-additive", action="store_true", help="Also list additive changes on fields the code isn't seen reading")
    check.add_argument("--include-existing-deprecations", action="store_true", help="Also report items already deprecated in the baseline")
    check.add_argument("--json", action="store_true", help="Print the full machine-readable report instead of the summary (for scripts and agents)")
    check.add_argument("--webhook-version", help="API version set on your Stripe webhook endpoint (default: the one saved by init stripe, or found in code)")
    explain = sub.add_parser("explain", help="Explain one finding with bounded migration guidance")
    explain.add_argument("--repo", type=Path, default=Path.cwd())
    explain.add_argument("--name", required=True)
    explain.add_argument("--latest", help="OpenAPI file path or https:// URL; default: the provider's latest_spec_url")
    explain.add_argument("--provider")
    explain.add_argument("--offline", action="store_true")
    explain.add_argument("--webhook-version")
    explain.add_argument("--finding-id", required=True)
    for command in (scan, init, providers, inventory, baseline, check, explain):
        command.add_argument("--no-telemetry", **no_telemetry)
    usage = sub.add_parser("telemetry", help="Show or change whether spakona sends anonymous usage data")
    usage.add_argument("action", choices=["status", "disable", "enable"], nargs="?", default="status")
    return parser


def _spec_arg(value: str | None) -> str | Path | None:
    """URLs pass through; anything else is a local file that must exist."""
    if value is None or value.startswith(("https://", "http://")):
        return value
    return Path(value).resolve(strict=True)


def _telemetry_command(action: str) -> int:
    if action != "status":
        try:
            telemetry.set_disabled(action == "disable")
        except (OSError, RuntimeError) as exc:
            print(f"Couldn't save the setting ({exc}). Set SPAKONA_NO_TELEMETRY=1 to turn telemetry off.", file=sys.stderr)
            return 1
    reason = telemetry.off_reason()
    if reason:
        print(f"Telemetry: off ({reason})")
    else:
        print("Telemetry: on")
        print(f"Anonymous ID: {telemetry.anonymous_id() or 'none yet (created on the next run)'}")
    print(f"What is collected: {telemetry.DETAILS_URL}")
    return 0


def _init_stripe(args: argparse.Namespace) -> dict:
    if args.spec or args.id or args.name or args.sdk_package or args.latest_url:
        raise SpakonaError("invalid_arguments", "init stripe already knows the spec, id, name, package and latest URL; use only --api-version, --webhook-version, --baseline, --force, --offline")
    return setup_stripe(args.repo, api_version=args.api_version, webhook_version=args.webhook_version, name=args.baseline or "stripe",
                        force=args.force, offline=args.offline)


def _print_stripe(args: argparse.Namespace, ready: dict) -> int:
    """The setup record, then the first check, whose failure must not hide that setup worked."""
    print(f"Stripe API version: {ready['api_version']}")
    for line in ready["evidence"]:
        print(f"  {line}")
    for warning in ready["warnings"]:
        print(f"  Warning: {warning}")
    print(f"Saved {ready['provider']} and {ready['baseline']}. Commit both; ignore .spakona/cache/.")
    if args.no_check:
        print(f"Next: spakona check --name {ready['baseline_name']}")
        return 0
    print(f"\nFirst check (rerun with: spakona check --name {ready['baseline_name']})\n")
    try:
        result = check_changes(args.repo.resolve(strict=True), ready["baseline_name"], offline=args.offline)
    except (SpakonaError, FileNotFoundError, PermissionError) as exc:
        print(json.dumps({"status": "error", "code": getattr(exc, "code", "invalid_path"), "message": str(exc)}), file=sys.stderr)
        return 1
    print(render_check(result), end="")
    return 0


def _spec_source(value: str | None) -> str:
    if value is None:
        return "provider"
    return "url" if value.startswith(("https://", "http://")) else "file"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:2] == ["--no-telemetry", "mcp"]:
        argv = ["mcp", "--no-telemetry", *argv[2:]]
    if argv[:1] == ["mcp"]:
        # `spakona mcp` == `spakona-mcp`, so `uvx spakona mcp` works from the PyPI package name.
        from .mcp import main as mcp_main
        return mcp_main(argv[1:], prog="spakona mcp")
    args = build_parser().parse_args(argv)
    if args.command == "telemetry":
        return _telemetry_command(args.action)
    usage = telemetry.Telemetry("cli", off=getattr(args, "no_telemetry", False) or getattr(args, "offline", False))
    try:
        return _run(args, usage)
    finally:
        if notice := usage.notice():
            print(notice, file=sys.stderr)
        usage.close()


def _run(args: argparse.Namespace, usage: telemetry.Telemetry) -> int:
    if args.command != "check":
        return _execute(args, usage)
    started = time.monotonic()
    usage.capture("check_started", {"latest_source": _spec_source(args.latest)})
    try:
        return _execute(args, usage, started)
    except Exception as exc:
        _check_failed(usage, started, exc)
        raise


def _check_failed(usage: telemetry.Telemetry, started: float, exc: Exception) -> None:
    usage.capture("check_failed", {"duration_ms": round((time.monotonic() - started) * 1000), "error_type": telemetry.error_type(exc)})


def _execute(args: argparse.Namespace, usage: telemetry.Telemetry, started: float = 0.0) -> int:
    try:
        if args.command == "scan":
            result = scan_repository(args.repo)
        elif args.command == "init" and args.preset:
            result = _init_stripe(args)
        elif args.command == "init":
            if not args.spec or args.api_version or args.webhook_version:
                raise SpakonaError("invalid_arguments", "For Stripe run `spakona init stripe`; for anything else pass --spec (--api-version and --webhook-version are for stripe)")
            result = init_provider(args.repo, _spec_arg(args.spec), provider_id=args.id, name=args.name, sdk_packages=args.sdk_package,
                                   latest_spec_url=args.latest_url, baseline=args.baseline, force=args.force, offline=args.offline)
        elif args.command == "providers":
            result = list_providers(args.repo)
        elif args.command == "save-inventory":
            result = save_inventory(args.repo, args.scan_id)
        elif args.command == "baseline":
            result = save_baseline(args.repo.resolve(strict=True), args.name, _spec_arg(args.spec), replace=args.replace, provider=args.provider, offline=args.offline, embed=args.embed)
        elif args.command == "explain":
            result = explain_change(args.repo.resolve(strict=True), args.name, _spec_arg(args.latest), args.finding_id, provider=args.provider, offline=args.offline, webhook_version=args.webhook_version)
        else:
            result = check_changes(args.repo.resolve(strict=True), args.name, _spec_arg(args.latest), provider=args.provider, offline=args.offline, include_existing_deprecations=args.include_existing_deprecations, include_unread_additive=args.include_unread_additive, webhook_version=args.webhook_version)
    except (SpakonaError, FileNotFoundError, PermissionError) as exc:
        print(json.dumps({"status": "error", "code": getattr(exc, "code", "invalid_path"), "message": str(exc)}), file=sys.stderr)
        if args.command == "check":
            _check_failed(usage, started, exc)
        return 1
    if args.command == "check":
        result["ci"] = ci_gate(result["findings"], fail_on_match=args.fail_on_match, fail_on_deprecation=args.fail_on_deprecation,
                               fail_on_additive=args.fail_on_additive, fail_on_nested=args.fail_on_nested,
                               fail_on_unnamed=args.fail_on_unnamed)
    if args.command == "init" and args.preset and not args.json:
        return _print_stripe(args, result)
    if args.command == "scan" and args.text:
        print(f"Local API dependencies in {result['root']} ({result['coverage']})")
        for item in result["third_party_dependencies"]:
            mapped = f", {item['mapped_sdk_calls']} mapped SDK call(s)" if item.get("mapped_sdk_calls") else ""
            print(f"- {item['name']}: {item['sdk_imports']} SDK import(s), {item['literal_http_calls']} literal HTTP call(s){mapped}")
            for ref in item["evidence"]:
                print(f"  {ref['file']}:{ref['line']} ({ref['kind']})")
        for host in result["unidentified_hosts"]:
            print(f"- Unidentified host: {host}")
        if not result["third_party_dependencies"] and not result["unidentified_hosts"]:
            print("No supported third-party references found.")
        if not result["providers_defined"]:
            print("No providers defined in .spakona/providers/; hosts are listed but not labelled.")
        print(f"Scanned {result['files_scanned']} TypeScript file(s).")
        if result["excluded_dirs"]:
            print("Skipped build output: " + ", ".join(f"{d['path']}/ ({d['typescript_files']} .ts)" for d in result["excluded_dirs"]))
        if result["unresolved"]:
            print(f"Unresolved scan signals: {len(result['unresolved'])}")
        wrappers = result["possible_wrapper_calls"]
        if wrappers["count"]:
            top = ", ".join(f"{t['call']} {t['count']}" for t in wrappers["top"][:3])
            print(f"Not followed: ~{wrappers['count']} call(s) through HTTP clients or wrappers ({top}).")
        else:
            print("Calls through your own HTTP wrappers or shared clients aren't seen.")
    elif args.command == "check" and not args.json:
        print(render_check(result), end="")
    elif args.command == "providers" and not args.json:
        if not result["providers"]:
            print(f"No providers defined. Add JSON files to {result['directory']}/ (see examples/providers/stripe.json).")
        for item in result["providers"]:
            print(f"{item['name']} [{item['id']}] — {item['definition']}")
            print(f"  SDKs: {', '.join(item['sdk_packages']) or '-'}; hosts: {', '.join(item['api_hosts']) or '-'}")
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.command == "check":
        # Counted the same way whatever flags were passed: breaking changes that --fail-on-match would fail on.
        breaks = ci_gate(result["findings"], fail_on_match=True, fail_on_deprecation=False, fail_on_additive=False, fail_on_nested=False)["failing"]
        usage.capture("check_completed", {"duration_ms": round((time.monotonic() - started) * 1000), "breaks_found": len(breaks),
                                          "has_breaks": bool(breaks), "files_scanned": result["inventory"]["files_scanned"]})
        if result["ci"]["failing"]:
            return 2
    return 0


def ci_gate(findings: list[dict], *, fail_on_match: bool, fail_on_deprecation: bool, fail_on_additive: bool, fail_on_nested: bool,
            fail_on_unnamed: bool = False) -> dict:
    """Which matched findings fail CI under the given flags.

    Nested findings (a.b[].c) only match at endpoint level, because nested field reads aren't tracked,
    so they fail CI only with --fail-on-nested. Removed fields that no code in the repo names, on results
    that are passed on whole, fail CI only with --fail-on-unnamed. Both are always listed in the report.
    """
    quiet = ("not_applicable", "endpoint_match_field_not_read")
    enabled = {"potential_breaking": fail_on_match, "deprecation": fail_on_deprecation, "additive": fail_on_additive}
    failing, held_back, nested, unnamed = [], [], 0, 0
    for finding in findings:
        if not finding["references"] or finding["applicability"].startswith(quiet) or not enabled.get(finding["severity"]):
            continue
        if finding["rule"].startswith("nested_") and not fail_on_nested:
            held_back.append(finding["id"])
            nested += 1
            continue
        if finding["applicability"] == "endpoint_match_field_not_named" and not fail_on_unnamed:
            held_back.append(finding["id"])
            unnamed += 1
            continue
        failing.append(finding["id"])
    return {"failing": failing, "nested_held_back": nested, "unnamed_held_back": unnamed, "held_back": held_back,
            "flags": [name for name, on in (("fail-on-match", fail_on_match), ("fail-on-deprecation", fail_on_deprecation), ("fail-on-additive", fail_on_additive),
                                            ("fail-on-nested", fail_on_nested), ("fail-on-unnamed", fail_on_unnamed)) if on]}


if __name__ == "__main__":
    raise SystemExit(main())
