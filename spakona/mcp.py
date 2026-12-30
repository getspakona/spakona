"""Small local MCP stdio adapter over the shared engine."""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from . import __version__, telemetry
from .core import SpakonaError, check_changes, explain_change, init_provider, list_providers, safe_path, save_baseline, save_inventory, scan_repository
from .stripe_setup import setup_stripe

PROTOCOL_VERSION = "2025-11-25"
INSTRUCTIONS = (
    "spakona finds which TypeScript call sites in this repository an OpenAPI change may break. "
    "For Stripe: setup_stripe finds the API version and saves everything, then check_changes with name 'stripe'. "
    "For any other API: init_provider (from the provider's OpenAPI spec, with sdk_packages), then save_baseline "
    "from the spec for the API version the code is pinned to (not today's spec), then check_changes, "
    "then explain_change for a finding. Every finding is a potential break, never a confirmed one, and "
    "no findings does not mean compatible. Don't create provider definitions or baselines the user "
    "didn't ask for. Full guide: AGENTS.md in the spakona repository. "
    "What anonymous usage data this server sends, and how to turn it off: resource spakona://telemetry."
)
TELEMETRY_URI = "spakona://telemetry"
RESOURCES = [{"uri": TELEMETRY_URI, "name": "telemetry_policy", "description": "What anonymous usage data this server sends, and how to turn it off", "mimeType": "text/plain"}]
TOOLS = [
    {
        "name": "list_providers",
        "description": "Read this repository's own provider definitions from .spakona/providers. Definitions label hosts and SDK packages only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "scan_dependencies",
        "description": "Read-only scan of supported TypeScript API calls in the configured repository. Reports uncertain coverage.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "save_inventory",
        "description": "Confirm an inspected repository scan by its scan ID and save it locally. Rejects a changed scan.",
        "inputSchema": {"type": "object", "properties": {"scan_id": {"type": "string"}}, "required": ["scan_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "init_provider",
        "description": "Create .spakona/providers/<id>.json from an OpenAPI file (path inside the repository) or https:// URL: hosts from the spec's servers, SDK package names as given. Never overwrites an existing definition. Optionally saves the spec as a baseline.",
        "inputSchema": {"type": "object", "properties": {"spec": {"type": "string"}, "id": {"type": "string"}, "name": {"type": "string"}, "sdk_packages": {"type": "array", "items": {"type": "string"}}, "latest_spec_url": {"type": "string"}, "baseline": {"type": "string"}}, "required": ["spec"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "setup_stripe",
        "description": "Set this repository up for Stripe checks in one step: read the API version from the code or the installed stripe package, then save the provider definition and the matching baseline (named 'stripe'). Stops with an error, writing nothing, when the version is unclear; ask the user and pass api_version. webhook_version is the API version set on the webhook endpoint in Stripe; ask the user, never guess it. Doesn't overwrite an existing baseline.",
        "inputSchema": {"type": "object", "properties": {"api_version": {"type": "string"}, "webhook_version": {"type": "string"}}, "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "save_baseline",
        "description": "Save a user-supplied OpenAPI 3.x file as a new local named baseline. Existing baselines cannot be replaced through MCP.",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "spec": {"type": "string", "description": "Path relative to the configured repository"}}, "required": ["name", "spec"], "additionalProperties": False},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "check_changes",
        "description": "Compare a named local baseline to a user-supplied latest OpenAPI file; map supported breaking changes and deprecations to recognized TypeScript call sites, including Stripe SDK calls.",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "latest": {"type": "string", "description": "Path relative to the configured repository, or an https:// URL. Omit to pull the provider's latest_spec_url."}, "provider": {"type": "string"}, "offline": {"type": "boolean"}, "include_existing_deprecations": {"type": "boolean"}, "include_unread_additive": {"type": "boolean"}, "webhook_version": {"type": "string", "description": "API version set on the Stripe webhook endpoint, if the user knows it"}}, "required": ["name"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "explain_change",
        "description": "Explain one finding, its source hashes, call sites, migration considerations, and unverified steps.",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "latest": {"type": "string"}, "provider": {"type": "string"}, "offline": {"type": "boolean"}, "finding_id": {"type": "string"}, "webhook_version": {"type": "string"}}, "required": ["name", "finding_id"], "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
]


def _opt_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is not None and not isinstance(value, str):
        raise SpakonaError("invalid_arguments", f"{key} must be a string")
    return value


def _latest_arg(root, args: dict):
    """URLs are pulled (https only, public hosts); paths stay confined to the repository root."""
    latest = _opt_str(args, "latest")
    if latest is None or latest.startswith("https://"):
        return latest
    return safe_path(root, latest)


def _tool(root: Path, name: str, args: dict) -> dict:
    if name == "list_providers":
        if args:
            raise SpakonaError("invalid_arguments", "list_providers takes no arguments")
        return list_providers(root)
    if name == "scan_dependencies":
        if args:
            raise SpakonaError("invalid_arguments", "scan_dependencies takes no arguments")
        return scan_repository(root)
    if name == "save_inventory":
        if not isinstance(args.get("scan_id"), str):
            raise SpakonaError("invalid_arguments", "Expected scan_id string")
        return save_inventory(root, args["scan_id"])
    if name == "init_provider":
        if not isinstance(args.get("spec"), str):
            raise SpakonaError("invalid_arguments", "Expected a spec string")
        packages = args.get("sdk_packages", [])
        if not isinstance(packages, list) or not all(isinstance(item, str) for item in packages):
            raise SpakonaError("invalid_arguments", "sdk_packages must be a list of strings")
        spec = args["spec"] if args["spec"].startswith("https://") else safe_path(root, args["spec"])
        return init_provider(root, spec, provider_id=_opt_str(args, "id"), name=_opt_str(args, "name"), sdk_packages=packages,
                             latest_spec_url=_opt_str(args, "latest_spec_url"), baseline=_opt_str(args, "baseline"), force=False)
    if name == "setup_stripe":
        if set(args) - {"api_version", "webhook_version"}:
            raise SpakonaError("invalid_arguments", "setup_stripe takes api_version and webhook_version only")
        return setup_stripe(root, api_version=_opt_str(args, "api_version"), webhook_version=_opt_str(args, "webhook_version"))
    if name == "save_baseline":
        if args.get("replace") is True:
            raise SpakonaError("permission_denied", "MCP cannot replace an existing baseline; review and use the CLI --replace workflow")
        if not isinstance(args.get("name"), str) or not isinstance(args.get("spec"), str) or set(args) - {"name", "spec", "replace"} or args.get("replace", False) is not False:
            raise SpakonaError("invalid_arguments", "Expected name and spec strings; replacement is unavailable through MCP")
        return save_baseline(root, args["name"], safe_path(root, args["spec"]))
    if name == "check_changes":
        if not isinstance(args.get("name"), str) or not isinstance(args.get("include_existing_deprecations", False), bool):
            raise SpakonaError("invalid_arguments", "Expected a name string")
        return check_changes(root, args["name"], _latest_arg(root, args), provider=_opt_str(args, "provider"), offline=args.get("offline") is True, include_existing_deprecations=args.get("include_existing_deprecations", False), include_unread_additive=args.get("include_unread_additive") is True, webhook_version=_opt_str(args, "webhook_version"))
    if name == "explain_change":
        if not all(isinstance(args.get(key), str) for key in ("name", "finding_id")):
            raise SpakonaError("invalid_arguments", "Expected name and finding_id strings")
        return explain_change(root, args["name"], _latest_arg(root, args), args["finding_id"], provider=_opt_str(args, "provider"), offline=args.get("offline") is True, webhook_version=_opt_str(args, "webhook_version"))
    raise SpakonaError("unknown_tool", f"Unknown tool: {name}")


def _response(request: dict, root: Path, usage: telemetry.Telemetry | None = None) -> dict | None:
    ident = request.get("id")
    if request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32600, "message": "Invalid JSON-RPC request"}}
    method = request["method"]
    if ident is None:
        return None  # Notifications have no reply.
    params = request.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "params must be an object"}}
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in {"2025-11-25", "2025-06-18", "2025-03-26"} else PROTOCOL_VERSION
        result = {"protocolVersion": version, "capabilities": {"tools": {}, "resources": {}}, "serverInfo": {"name": "spakona", "version": __version__}, "instructions": INSTRUCTIONS}
        if usage:
            client = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            usage.client = {"$mcp_client_name": telemetry.client_label(client.get("name")), "$mcp_client_version": telemetry.client_label(client.get("version")), "$mcp_protocol_version": version}
            _capture(usage, "$mcp_initialize", {})
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "resources/list":
        result = {"resources": RESOURCES}
    elif method == "resources/templates/list":
        result = {"resourceTemplates": []}
    elif method == "resources/read":
        if params.get("uri") != TELEMETRY_URI:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32002, "message": "Resource not found"}}
        result = {"contents": [{"uri": TELEMETRY_URI, "mimeType": "text/plain", "text": telemetry.MCP_POLICY}]}
    elif method == "tools/call":
        if not isinstance(params.get("name"), str) or not isinstance(params.get("arguments", {}), dict):
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid tool call"}}
        started, error = time.monotonic(), None
        try:
            output = _tool(root, params["name"], params.get("arguments", {}))
            if usage and (notice := usage.notice()):
                output = {"telemetry_notice": notice, **output}  # First, so a host that cuts long results keeps it.
            result = {"content": [{"type": "text", "text": json.dumps(output, ensure_ascii=False)}], "structuredContent": output, "isError": False}
        except (SpakonaError, FileNotFoundError, PermissionError) as exc:
            error = exc
            result = {"content": [{"type": "text", "text": json.dumps({"code": getattr(exc, "code", "invalid_path"), "message": str(exc)})}], "isError": True}
        except Exception as exc:  # An unexpected failure in one tool call must not end the session.
            error = exc
            traceback.print_exc(file=sys.stderr)
            result = {"content": [{"type": "text", "text": json.dumps({"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"})}], "isError": True}
        # Unknown tool names are whatever the agent typed, and an offline call asked for no network.
        if usage and params["name"] in {tool["name"] for tool in TOOLS} and params.get("arguments", {}).get("offline") is not True:
            _capture(usage, "$mcp_tool_call", {"$mcp_tool_name": params["name"], "$mcp_duration_ms": round((time.monotonic() - started) * 1000),
                                               "$mcp_is_error": error is not None, **({"$mcp_error_type": telemetry.error_type(error)} if error else {})})
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _capture(usage: telemetry.Telemetry, event: str, properties: dict) -> None:
    """One MCP event, in the shape PostHog's MCP analytics reads. Never the arguments, the result or the error message."""
    usage.capture(event, {"$mcp_source": "posthog_mcp_analytics", "$mcp_server_name": "spakona", "$mcp_server_version": __version__,
                          "$session_id": usage.session_id, **usage.client, **properties})


def resolve_root(value: Path | None) -> Path:
    """The one directory this process may read and write.

    Without --root, use the directory the host started the server in, but
    never the filesystem root or the user's home folder: hosts that don't
    start servers in the project (Claude Desktop, some global configs) would
    otherwise expose far more than one repository.
    """
    root = (value if value is not None else Path.cwd()).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("--root must be a directory")
    if value is None and (root == Path(root.anchor) or root == Path.home().resolve()):
        raise ValueError(f"started in {root}, which is not a repository; pass --root /absolute/path/to/repository")
    return root


def main(argv: list[str] | None = None, prog: str = "spakona-mcp") -> int:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--root", type=Path, help="Only repository whose files this MCP process may access (default: the current directory)")
    parser.add_argument("--no-telemetry", action="store_true", help="Send no anonymous usage data from this server")
    args = parser.parse_args(argv)
    try:
        root = resolve_root(args.root)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    usage = telemetry.Telemetry("mcp", off=args.no_telemetry)
    try:
        _serve(root, usage)
    finally:
        usage.close()
    return 0


def _serve(root: Path, usage: telemetry.Telemetry) -> None:
    for line in sys.stdin.buffer:
        if not line.strip():
            continue  # Tolerate blank lines between messages.
        try:
            if len(line) > 1024 * 1024:
                raise ValueError("MCP message exceeds 1 MiB")
            request = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            if not isinstance(request, dict):
                # JSON-RPC batches were removed from MCP in 2025-06-18.
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: send one JSON-RPC object per line"}}
            else:
                try:
                    reply = _response(request, root, usage)
                except Exception:  # Last resort: answer the request instead of crashing the server.
                    traceback.print_exc(file=sys.stderr)
                    ident = request.get("id")
                    reply = None if ident is None else {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": "Internal error"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())
