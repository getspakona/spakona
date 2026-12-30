"""Shared local discovery, user-defined providers, immutable baselines, and bounded OpenAPI comparison."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yaml

from . import __version__
from .fetch import FetchError, fetch_spec
from .http_flow import literal_result_use
from .stripe_sdk import ModuleIndex, StripeResolver, payload_callees, sdk_events, sdk_operations, sdk_types, webhook_facts

# 32 MiB fits large provider-published specs; revisit if a real spec exceeds it.
MAX_SPEC_BYTES = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_CALL_BYTES = 16 * 1024
STATE_DIR = ".spakona"
PROVIDERS_DIR = "providers"
MAX_PROVIDER_BYTES = 64 * 1024
EXCLUDED = {"node_modules", ".git", "dist", "build", "coverage", ".next", STATE_DIR}
QUIET_EXCLUDED = {"node_modules", ".git", STATE_DIR}  # skipped without mention: never the user's own source
SOURCE_SUFFIXES = {".ts", ".tsx", ".mts", ".cts"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
PROVIDER_KEYS = {"schema_version", "id", "name", "api_hosts", "sdk_packages", "contract_source", "latest_spec_url", "notes"}
HOSTNAME = re.compile(r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
NPM_PACKAGE = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*")
URL_CALL = re.compile(r"\b(fetch|axios(?:\.(?:get|post|put|patch|delete))?)\s*\(\s*(['\"`])((?:https?://)[^'\"`\s]+)\2")
# Calls through a client or wrapper whose name suggests HTTP (httpClient.sendRequest, mailjetApi.get, ...).
# A heuristic count, not resolved calls: it exists so a clean result can say how much traffic it didn't see.
WRAPPER_CALL = re.compile(r"\b([A-Za-z_$][\w$]*(?:Http|http|HTTP|Api|api|API|Request|request|Client|client)[\w$]*|api|http|request)\s*\.\s*(sendRequest|request|get|post|put|patch|delete|head)\s*(?:<[^<>()]{0,200}>)?\s*\(")
WRAPPER_IGNORED = {"axios", "redisClient", "prismaClient", "dbClient", "s3Client", "queryClient", "apolloClient", "redis", "mongoClient", "pgClient", "supabaseClient", "sqsClient", "dynamoClient", "esClient", "elasticClient"}
VERSION_HEADER = re.compile(r"['\"](?:Stripe-Version|X-Api-Version|X-GitHub-Api-Version)['\"]\s*:\s*['\"]([^'\"]+)['\"]", re.I)


class SpakonaError(ValueError):
    """A user-correctable input or coverage error."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def providers_dir(root: Path) -> Path:
    return root.resolve(strict=True) / STATE_DIR / PROVIDERS_DIR


def load_providers(root: Path) -> list[dict]:
    """Read the repository's own provider definitions from .spakona/providers/*.json.

    Spakona ships no provider catalog. A definition only labels exact API hosts and
    SDK package names; it never implies endpoint coverage or version applicability.
    """
    root = root.resolve(strict=True)
    directory = providers_dir(root)
    if not directory.exists():
        return []
    if directory.is_symlink() or not directory.is_dir() or not directory.resolve(strict=True).is_relative_to(root):
        raise SpakonaError("invalid_provider", f"{STATE_DIR}/{PROVIDERS_DIR} must be a real directory inside the repository")
    providers, hosts, packages = [], {}, {}
    for path in sorted(directory.glob("*.json")):
        relative = str(path.relative_to(root))
        if path.is_symlink():
            raise SpakonaError("invalid_provider", f"Provider definitions cannot be symlinks: {relative}")
        try:
            item = json.loads(_read_bounded(path, MAX_PROVIDER_BYTES))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SpakonaError("invalid_provider", f"Invalid JSON in {relative}: {exc}") from exc
        if not isinstance(item, dict):
            raise SpakonaError("invalid_provider", f"{relative} must contain a JSON object")
        unknown = set(item) - PROVIDER_KEYS
        if unknown:
            raise SpakonaError("invalid_provider", f"{relative} has unknown field(s): {', '.join(sorted(unknown))}")
        if item.get("schema_version") != 1:
            raise SpakonaError("invalid_provider", f"{relative} must set schema_version to 1")
        provider_id = item.get("id")
        if not isinstance(provider_id, str) or not PROVIDER_ID.fullmatch(provider_id):
            raise SpakonaError("invalid_provider", f"{relative}: id must be 1-64 lowercase letters, digits, '_' or '-'")
        if path.stem != provider_id:
            raise SpakonaError("invalid_provider", f"{relative}: file name must match id ({provider_id}.json)")
        if not isinstance(item.get("name"), str) or not item["name"].strip():
            raise SpakonaError("invalid_provider", f"{relative}: name must be a non-empty string")
        api_hosts = item.get("api_hosts", [])
        sdk_packages = item.get("sdk_packages", [])
        if not isinstance(api_hosts, list) or not all(isinstance(h, str) and HOSTNAME.fullmatch(h) for h in api_hosts):
            raise SpakonaError("invalid_provider", f"{relative}: api_hosts must be a list of lowercase hostnames (no scheme or path)")
        if not isinstance(sdk_packages, list) or not all(isinstance(n, str) and NPM_PACKAGE.fullmatch(n) for n in sdk_packages):
            raise SpakonaError("invalid_provider", f"{relative}: sdk_packages must be a list of npm package names")
        if not api_hosts and not sdk_packages:
            raise SpakonaError("invalid_provider", f"{relative}: define at least one api_host or sdk_package")
        for key in ("contract_source", "notes"):
            if key in item and not isinstance(item[key], str):
                raise SpakonaError("invalid_provider", f"{relative}: {key} must be a string")
        if "latest_spec_url" in item and (not isinstance(item["latest_spec_url"], str) or not item["latest_spec_url"].startswith("https://")):
            raise SpakonaError("invalid_provider", f"{relative}: latest_spec_url must be an https:// URL")
        for host in api_hosts:
            if hosts.setdefault(host, provider_id) != provider_id:
                raise SpakonaError("invalid_provider", f"Host {host} is claimed by both {hosts[host]} and {provider_id}")
        for package in sdk_packages:
            if packages.setdefault(package, provider_id) != provider_id:
                raise SpakonaError("invalid_provider", f"Package {package} is claimed by both {packages[package]} and {provider_id}")
        providers.append({**item, "api_hosts": api_hosts, "sdk_packages": sdk_packages, "definition": relative})
    return providers


def list_providers(root: Path) -> dict:
    """Return the repository's own provider definitions; this is not a validation claim."""
    root = root.resolve(strict=True)
    return {"schema_version": 1, "directory": f"{STATE_DIR}/{PROVIDERS_DIR}", "providers": load_providers(root),
            "note": "Providers are user-defined labels for exact API hosts and SDK packages. They do not imply endpoint coverage."}


def _read_bounded(path: Path, limit: int) -> bytes:
    try:
        if not path.is_file() or path.stat().st_size > limit:
            raise SpakonaError("invalid_file", f"Missing or oversized file: {path}")
        return path.read_bytes()
    except OSError as exc:
        raise SpakonaError("invalid_file", f"Cannot read {path}: {exc}") from exc


def safe_path(root: Path, value: str | Path) -> Path:
    """Resolve an MCP path under its configured repository root."""
    root = root.resolve(strict=True)
    candidate = (root / value).resolve(strict=False)
    if not candidate.is_relative_to(root):
        raise SpakonaError("permission_denied", "Path escapes the configured repository root")
    return candidate


def load_spec(path: Path) -> tuple[dict, str]:
    raw = _read_bounded(path, MAX_SPEC_BYTES)
    try:
        source = raw.decode("utf-8")
        if path.suffix.lower() == ".json":
            spec = json.loads(source)
        else:
            if any(isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken)) for token in yaml.scan(source)):
                raise SpakonaError("unsupported_spec", "YAML anchors and aliases are unsupported")
            spec = yaml.safe_load(source)
    except (json.JSONDecodeError, yaml.YAMLError, UnicodeDecodeError, RecursionError) as exc:
        raise SpakonaError("invalid_spec", f"Invalid YAML/JSON in {path}: {exc}") from exc
    if not isinstance(spec, dict) or not str(spec.get("openapi", "")).startswith("3.") or not isinstance(spec.get("paths"), dict):
        raise SpakonaError("invalid_spec", "Expected OpenAPI 3.x with a paths object")
    try:
        spec = json.loads(json.dumps(spec, default=str, ensure_ascii=False))
    except (RecursionError, TypeError, ValueError) as exc:
        raise SpakonaError("invalid_spec", f"Unsupported document structure in {path}: {exc}") from exc
    _validate_refs(spec)
    return spec, _digest(raw)


def _validate_refs(spec: dict) -> None:
    """Reject remote or broken references before a source becomes a baseline."""
    stack = [spec]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if "$ref" in value:
                _pointer_target(spec, value["$ref"])
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)


def _pointer_target(spec: dict, ref: object) -> object:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise SpakonaError("unsupported_spec", f"Only internal JSON Pointer $ref values are supported: {ref}")
    target: object = spec
    for part in ref[2:].split("/"):
        if re.search(r"~(?![01])", part):
            raise SpakonaError("unsupported_spec", f"Invalid JSON Pointer: {ref}")
        key = part.replace("~1", "/").replace("~0", "~")
        try:
            if isinstance(target, list):
                if not key.isdecimal():
                    raise KeyError(key)
                target = target[int(key)]
            else:
                target = target[key]
        except (KeyError, IndexError, ValueError, TypeError):
            raise SpakonaError("unsupported_spec", f"Unresolved $ref: {ref}") from None
    return target


def _resolve(spec: dict, value: object) -> object:
    """Follow only internal pointers needed by the supported comparison rules."""
    seen = set()
    while isinstance(value, dict) and "$ref" in value:
        ref = value["$ref"]
        if set(value) - {"$ref", "summary", "description"}:
            raise SpakonaError("unsupported_spec", f"$ref siblings are unsupported in compared structures: {ref}")
        if ref in seen or len(seen) >= 32:
            raise SpakonaError("unsupported_spec", f"Unsupported or circular $ref: {ref}")
        seen.add(ref)
        value = _pointer_target(spec, ref)
    return value


def _workspace_package(root: Path, path: Path) -> tuple[str, str, dict] | None:
    """(name, directory, entry points) of a workspace package, so `@acme/utils` imports resolve to its source."""
    try:
        data = json.loads(_read_bounded(path, MAX_PROVIDER_BYTES))
    except (SpakonaError, OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        return None
    entries: dict[str, str] = {}
    exports = data.get("exports")
    if isinstance(exports, str):
        exports = {".": exports}
    if isinstance(exports, dict):
        for key, target in exports.items():
            if isinstance(target, dict):  # conditional exports: prefer source-ish conditions
                target = next((target[c] for c in ("types", "import", "default", "require", "node") if isinstance(target.get(c), str)), None)
            if isinstance(key, str) and key.startswith(".") and isinstance(target, str):
                entries[key] = target
    for field in ("types", "typings", "module", "main"):
        if "." not in entries and isinstance(data.get(field), str):
            entries["."] = data[field]
    return data["name"], path.parent.relative_to(root).as_posix(), entries


def scan_repository(root: Path) -> dict:
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise SpakonaError("invalid_repository", "Repository root must be a directory")
    providers = load_providers(root)
    api_hosts = {host: item["id"] for item in providers for host in item["api_hosts"]}
    sdk_packages = {package: item["id"] for item in providers for package in item["sdk_packages"]}
    sdk_import = re.compile(r"\b(?:from\s*|require\s*\(\s*)['\"](" + "|".join(map(re.escape, sdk_packages)) + r")['\"]") if sdk_packages else None
    references: list[dict] = []
    skipped: list[dict] = []
    file_hashes: list[tuple[str, str]] = []
    eligible: list[str] = []
    excluded_dirs: list[dict] = []
    wrapper_calls: Counter = Counter()
    packages: dict[str, tuple[str, dict]] = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        for d in sorted(dirs):
            if d in EXCLUDED and d not in QUIET_EXCLUDED and not (Path(directory) / d).is_symlink():
                # Build output is skipped on purpose, but say so: it may hold the only copy of some calls.
                count = sum(1 for _, _, inner in os.walk(Path(directory) / d, followlinks=False) for f in inner if Path(f).suffix in SOURCE_SUFFIXES)
                if count:
                    excluded_dirs.append({"path": (Path(directory) / d).relative_to(root).as_posix(), "typescript_files": count})
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED and not (Path(directory) / d).is_symlink())
        for filename in sorted(files):
            path = Path(directory) / filename
            if filename == "package.json" and not path.is_symlink():
                manifest = _workspace_package(root, path)
                if manifest:
                    packages.setdefault(manifest[0], manifest[1:])
                continue
            if path.suffix not in SOURCE_SUFFIXES or path.is_symlink() or filename.endswith((".d.ts", ".min.ts", ".generated.ts")):
                continue
            eligible.append(path.relative_to(root).as_posix())

    def read_clean(relative: str) -> str | None:
        try:
            return _without_comments(_read_bounded(root / relative, MAX_SOURCE_BYTES).decode("utf-8"))
        except (SpakonaError, UnicodeDecodeError):
            return None

    webhooks: dict[str, list[dict]] = {"handlers": [], "endpoint_versions": []}
    callees: set[str] = set()
    stripe = StripeResolver(ModuleIndex(eligible, packages), read_clean)
    for relative in eligible:
        try:
            raw = _read_bounded(root / relative, MAX_SOURCE_BYTES)
            source = raw.decode("utf-8")
        except (SpakonaError, UnicodeDecodeError):
            skipped.append({"file": relative, "reason": "unreadable_or_oversized"})
            continue
        file_hashes.append((relative, _digest(raw)))
        for match in URL_CALL.finditer(source):
            url = match.group(3)
            if "${" in url:
                skipped.append({"file": relative, "reason": "templated_http_url"})
                continue
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                continue
            references.append({
                "file": relative, "line": source.count("\n", 0, match.start()) + 1,
                "kind": "literal_http", "host": parsed.hostname.lower(),
                "provider": api_hosts.get(parsed.hostname.lower()),
                "path": parsed.path or "/", "method": _method_at(source, match),
                "api_version": _version_at_call(source, match), "confidence": "exact_url",
                **_literal_use(source, match),
            })
        for match in (sdk_import.finditer(source) if sdk_import else ()):
            references.append({
                "file": relative, "line": source.count("\n", 0, match.start()) + 1,
                "kind": "sdk_import", "provider": sdk_packages[match.group(1)],
                "package": match.group(1), "api_version": None,
                "confidence": "endpoint_unknown",
            })
        clean = _without_comments(source)
        references.extend(stripe.calls(clean, relative, sdk_packages.get("stripe")))
        if "constructEvent" in clean or "webhookEndpoints" in clean:
            facts = webhook_facts(clean)
            webhooks["handlers"].extend({"file": relative, "line": line} for line in facts["handlers"])
            webhooks["endpoint_versions"].extend({"file": relative, **item} for item in facts["endpoint_versions"])
        if re.search(r"\bdata\s*\??\.\s*object\b", clean):
            callees |= payload_callees(clean)
        for match in WRAPPER_CALL.finditer(clean):
            if match.group(1) not in WRAPPER_IGNORED:
                wrapper_calls[f"{match.group(1)}.{match.group(2)}"] += 1
        # These patterns show that the scan cannot prove full coverage.
        if re.search(r"\b(?:fetch|axios)\s*\(\s*[^'\"`]", source) or re.search(r"\bfetch\s*\(\s*['\"`](?!https?://)", source):
            skipped.append({"file": relative, "reason": "possible_dynamic_http_call"})
    for ref in references:
        # A typed parameter gets webhook payloads when a function of that name is handed event.data.object somewhere.
        if ref.pop("parameter_of", None) in callees:
            ref["origin"] = "webhook_parameter"
    references.sort(key=lambda x: (x["file"], x["line"], x["kind"]))
    skipped.sort(key=lambda x: (x["file"], x["reason"]))
    provider_records = [{key: item[key] for key in ("id", "api_hosts", "sdk_packages")} for item in providers]
    fingerprint = _digest(json.dumps({"files": file_hashes, "references": references, "unresolved": skipped, "providers": provider_records}, sort_keys=True).encode())
    dependencies = []
    for provider in providers:
        matched = [ref for ref in references if ref.get("provider") == provider["id"]]
        if matched:
            dependencies.append({
                "provider": provider["id"], "name": provider["name"],
                "definition": provider["definition"],
                "sdk_imports": sum(ref["kind"] == "sdk_import" for ref in matched),
                "literal_http_calls": sum(ref["kind"] == "literal_http" for ref in matched),
                "mapped_sdk_calls": sum(ref["kind"] == "sdk_endpoint_call" for ref in matched),
                "evidence": [{"file": ref["file"], "line": ref["line"], "kind": ref["kind"]} for ref in matched],
            })
    return {
        "schema_version": 1, "engine_version": __version__, "root": str(root),
        "scan_id": fingerprint,
        "references": references, "third_party_dependencies": dependencies,
        "providers_defined": len(providers),
        "unidentified_hosts": sorted({ref["host"] for ref in references if ref["kind"] == "literal_http" and not ref["provider"]}),
        "coverage": "partial" if skipped or wrapper_calls or any(r["kind"] == "sdk_import" for r in references) else "bounded_static_scan",
        "limits": ["TypeScript only", "literal HTTP URLs and Stripe SDK calls on recognised clients only", "SDK imports alone do not identify endpoints", "providers are user-defined labels and do not imply contract validation", "Stripe clients are followed through local and cross-file imports, factories and Stripe type annotations; dependency injection, dynamic imports and custom base URLs are unresolved", "inline headers are static call-site hints"],
        "unresolved": skipped,
        "files_scanned": len(file_hashes), "excluded_dirs": excluded_dirs, "stripe_webhooks": webhooks,
        "possible_wrapper_calls": {"count": sum(wrapper_calls.values()), "top": [{"call": call, "count": n} for call, n in wrapper_calls.most_common(5)],
                                   "note": "Heuristic count of calls through HTTP-named clients or wrappers; not resolved to endpoints or providers."},
    }


def _without_comments(source: str) -> str:
    """Blank JavaScript comments while preserving strings, offsets, and newlines."""
    chars = list(source)
    quote = None
    escaped = False
    index = 0
    while index < len(chars):
        char = chars[index]
        next_char = chars[index + 1] if index + 1 < len(chars) else ""
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            index += 1
            continue
        if char in "'\"`":
            quote = char
            index += 1
            continue
        if char == "/" and next_char in {"/", "*"}:
            block = next_char == "*"
            chars[index] = chars[index + 1] = " "
            index += 2
            while index < len(chars):
                if block and chars[index:index + 2] == ["*", "/"]:
                    chars[index] = chars[index + 1] = " "
                    index += 2
                    break
                if not block and chars[index] == "\n":
                    break
                if chars[index] != "\n":
                    chars[index] = " "
                index += 1
            continue
        index += 1
    return "".join(chars)


def save_inventory(root: Path, expected_scan_id: str) -> dict:
    """Confirm and persist the current scan, rejecting a changed repository scan."""
    inventory = scan_repository(root)
    if inventory["scan_id"] != expected_scan_id:
        raise SpakonaError("revision_conflict", "Repository scan changed; inspect a fresh scan before saving")
    target = root.resolve(strict=True) / STATE_DIR / "inventory.json"
    if not target.resolve(strict=False).is_relative_to(root.resolve(strict=True)):
        raise SpakonaError("permission_denied", "Inventory path escapes the repository root")
    target.parent.mkdir(parents=True, exist_ok=True)
    record = {"confirmed_at": _utc_now(), "inventory": inventory}
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".inventory-", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(json.dumps(record, indent=2, ensure_ascii=False).encode())
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return {"status": "inventory_saved", "path": str(target), "scan_id": expected_scan_id, "confirmed_at": record["confirmed_at"]}


def _method_at(source: str, match: re.Match) -> str | None:
    name = match.group(1)
    if "." in name:
        return name.rsplit(".", 1)[1].upper()
    tail = source[match.end():match.end() + 400]
    found = re.search(r"\bmethod\s*:\s*['\"]([A-Za-z]+)['\"]", tail)
    return found.group(1).upper() if found else ("GET" if name == "fetch" else None)


def _version_at_call(source: str, match: re.Match) -> str | None:
    """Read only an inline header inside this literal call, not another call in the file."""
    found = VERSION_HEADER.search(_call_body(source, match))
    return found.group(1) if found else None


def _call_body(source: str, match: re.Match) -> str:
    """Return the bounded remainder of a literal call through its matching paren."""
    depth, quote, escaped = 1, None, False
    for index in range(match.end(), min(len(source), match.end() + MAX_CALL_BYTES)):
        char = source[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "'\"`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[match.end():index]
    return ""


def _literal_use(source: str, match: re.Match) -> dict:
    """response_fields and result_use for a literal fetch/axios call (see http_flow)."""
    call_end = match.end() + len(_call_body(source, match)) + 1
    return literal_result_use(source, "fetch" if match.group(1) == "fetch" else "axios", match.start(), call_end)


# Spec-only pseudo-paths such as /v1/accounts/{account}/x-stripeParametersOverride_card/{id}:
# a vendor-extension name used as a path segment, never a URL a client calls.
VENDOR_PSEUDO_SEGMENT = re.compile(r"/x-[a-z]+[A-Z][\w]*(?=/|$)")


def _operations(spec: dict) -> dict[tuple[str, str], dict]:
    operations = {}
    for path, item in spec["paths"].items():
        if VENDOR_PSEUDO_SEGMENT.search(path):
            continue
        item = _resolve(spec, item)
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            operation = _resolve(spec, operation)
            if method.lower() in HTTP_METHODS and isinstance(operation, dict):
                operations[(method.upper(), path)] = operation
    return operations


def _required_parameters(spec: dict, operation: dict) -> set[tuple[str, str]]:
    parameters = [_resolve(spec, p) for p in operation.get("parameters", [])]
    return {(p.get("in"), p.get("name")) for p in parameters if isinstance(p, dict) and p.get("required") and p.get("in") != "path"}


def _required_body_properties(spec: dict, operation: dict) -> set[str]:
    result = set()
    body = _resolve(spec, operation.get("requestBody", {}))
    if not isinstance(body, dict):
        return result
    for media in body.get("content", {}).values():
        if isinstance(media, dict):
            result.update(_schema_required(spec, media.get("schema", {})))
    return result


MAX_SCHEMA_DEPTH = 8
OPEN = "open"  # a schema whose properties can't be listed (free-form object, untyped variant)


def _schema_types(spec: dict, schema: object, depth: int = 0) -> set[str] | None:
    """Types a value may take; None when unknown. Handles 3.0 nullable and 3.1 type arrays."""
    schema = _resolve(spec, schema)
    if not isinstance(schema, dict) or depth > MAX_SCHEMA_DEPTH:
        return None
    declared = schema.get("type")
    types = set(declared) if isinstance(declared, list) else ({declared} if isinstance(declared, str) else set())
    if schema.get("nullable") is True:
        types.add("null")
    variants = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(variants, list) and variants:
        for variant in variants:
            sub = _schema_types(spec, variant, depth + 1)
            if sub is None:
                return None
            types |= sub
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf"), list) else []:
        sub = _schema_types(spec, part, depth + 1)
        if sub:
            types = (types & sub) if types else set(sub)
    if not declared and "properties" in schema:
        types.add("object")
    if not declared and isinstance(schema.get("enum"), list) and schema["enum"]:
        types |= {"null" if v is None else "boolean" if isinstance(v, bool) else "integer" if isinstance(v, int) else "number" if isinstance(v, float) else "string" if isinstance(v, str) else "object" for v in schema["enum"]}
    return types or None


def _schema_properties(spec: dict, schema: object, depth: int = 0) -> dict[str, dict] | str:
    """Top-level properties a response may carry, through $ref, allOf, anyOf and oneOf.

    anyOf/oneOf: a property counts as present when any variant has it, so a response that
    becomes a union (for example object | deleted object) doesn't read as every property removed.
    Returns OPEN when some variant can't be listed, so callers skip removal checks instead of guessing.
    """
    schema = _resolve(spec, schema)
    if not isinstance(schema, dict) or depth > MAX_SCHEMA_DEPTH:
        return OPEN
    props: dict[str, dict] = {}
    is_open = False
    if isinstance(schema.get("properties"), dict):
        props.update({k: v for k, v in schema["properties"].items() if isinstance(_resolve(spec, v), dict)})
    for key in ("allOf", "anyOf", "oneOf"):
        parts = schema.get(key)
        if not isinstance(parts, list):
            continue
        for part in parts:
            sub = _schema_properties(spec, part, depth + 1)
            if sub == OPEN:
                if key != "allOf":
                    is_open = True
                continue
            for name, value in sub.items():
                if name in props and key != "allOf":
                    props[name] = {"anyOf": [props[name], value]}
                else:
                    props.setdefault(name, value)
    composed = any(isinstance(schema.get(k), list) for k in ("allOf", "anyOf", "oneOf"))
    if not props and not composed:
        return OPEN
    return OPEN if is_open else props


def _schema_required(spec: dict, schema: object, depth: int = 0) -> set[str]:
    """Request properties required whichever variant the caller sends."""
    schema = _resolve(spec, schema)
    if not isinstance(schema, dict) or depth > MAX_SCHEMA_DEPTH:
        return set()
    required = {r for r in schema.get("required", []) if isinstance(r, str)}
    for part in schema.get("allOf", []) if isinstance(schema.get("allOf"), list) else []:
        required |= _schema_required(spec, part, depth + 1)
    for key in ("anyOf", "oneOf"):
        parts = schema.get(key)
        if isinstance(parts, list) and parts:
            common = None
            for part in parts:
                sub = _schema_required(spec, part, depth + 1)
                common = sub if common is None else common & sub
            required |= common or set()
    return required


def _response_properties(spec: dict, operation: dict) -> dict[str, dict] | str:
    """Union of top-level properties across 2xx JSON responses; OPEN if any can't be listed."""
    props: dict[str, dict] = {}
    seen = False
    for status, response in operation.get("responses", {}).items():
        response = _resolve(spec, response)
        if not (str(status).startswith("2") and isinstance(response, dict)):
            continue
        for media_type, media in response.get("content", {}).items():
            if not isinstance(media, dict) or "json" not in str(media_type).lower():
                continue
            seen = True
            sub = _schema_properties(spec, media.get("schema", {}))
            if sub == OPEN:
                return OPEN
            for name, value in sub.items():
                props[name] = {"anyOf": [props[name], value]} if name in props else value
    return props if seen else OPEN


MAX_NESTED_DEPTH = 3  # levels below the top-level response properties
NESTED_GROUP_AT = 3  # more removed siblings than this under one parent become one finding


def _property_tree(spec: dict, top: dict[str, dict]) -> tuple[dict[str, object], set[str]]:
    """Every response property path down to MAX_NESTED_DEPTH, e.g. "items", "items.data[]", "items.data[].price".

    Returns (path -> schema, paths whose children can't be listed). Stops at reference cycles.
    """
    tree: dict[str, object] = {}
    opaque: set[str] = set()

    def ref_names(schema: object) -> set[str]:
        found = set()
        stack = [schema]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if isinstance(item.get("$ref"), str):
                    found.add(item["$ref"])
                for key in ("anyOf", "oneOf", "allOf"):
                    if isinstance(item.get(key), list):
                        stack.extend(item[key])
        return found

    def walk(path: str, schema: object, depth: int, seen: frozenset) -> None:
        tree[path] = schema
        if depth >= MAX_NESTED_DEPTH:
            return
        refs = ref_names(schema)
        if refs & seen:
            return
        seen = seen | refs
        resolved = _resolve(spec, schema)
        if not isinstance(resolved, dict):
            return
        types = _schema_types(spec, schema) or set()
        items = _array_items(spec, resolved)
        if items is not None:
            walk(f"{path}[]", items, depth + 1, seen)
            return
        if "object" not in types and not any(k in resolved for k in ("properties", "anyOf", "oneOf", "allOf")):
            return
        children = _schema_properties(spec, schema)
        if children == OPEN:
            opaque.add(path)
            return
        for name, child in children.items():
            walk(f"{path}.{name}", child, depth + 1, seen)

    for name, schema in top.items():
        walk(name, schema, 0, frozenset())
    return tree, opaque


def _array_items(spec: dict, schema: dict) -> object | None:
    """The item schema when every variant of this schema is an array."""
    if schema.get("type") == "array" or (isinstance(schema.get("type"), list) and "array" in schema["type"] and "object" not in schema["type"]):
        return schema.get("items", {})
    return None


def _enum_values(spec: dict, schema: object) -> set | None:
    schema = _resolve(spec, schema)
    if not isinstance(schema, dict):
        return None
    if isinstance(schema.get("enum"), list):
        return {json.dumps(v, sort_keys=True) for v in schema["enum"] if v is not None}
    variants = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(variants, list):
        values = set()
        enumerated = False
        for variant in variants:
            sub = _enum_values(spec, variant)
            if sub is not None:
                enumerated = True
                values |= sub
            elif ((_schema_types(spec, variant) or set()) - {"null"}) & {"string", "integer", "number"}:
                return None  # a free-form scalar variant: any value already allowed
        return values if enumerated else None
    return None


def _type_change(old: set[str] | None, new: set[str] | None, new_schema: object = None, spec: dict | None = None) -> set[str]:
    """Types the new schema can return that the old one couldn't; null and integer-within-number aren't breaks here.

    An id that became expandable (the provider marks it, e.g. Stripe's x-expansionResources) only returns
    the object when the caller asks for it, so string -> string|object isn't reported for it.
    """
    if not old or not new:
        return set()
    added = new - old - {"null"}
    if "number" in old:
        added.discard("integer")
    if added == {"object"} and spec is not None:
        resolved = _resolve(spec, new_schema)
        if isinstance(resolved, dict) and "x-expansionResources" in resolved:
            return set()
    return added


def _deprecated_parameters(spec: dict, operation: dict) -> set[tuple[str, str]]:
    parameters = [_resolve(spec, p) for p in operation.get("parameters", [])]
    return {(p.get("in"), p.get("name")) for p in parameters if isinstance(p, dict) and p.get("deprecated") is True}


def _deprecated_body_properties(spec: dict, operation: dict) -> set[str]:
    body = _resolve(spec, operation.get("requestBody", {}))
    names = set()
    if isinstance(body, dict):
        for media in body.get("content", {}).values():
            if isinstance(media, dict):
                schema = _resolve(spec, media.get("schema", {}))
                if isinstance(schema, dict):
                    names.update(k for k, v in schema.get("properties", {}).items() if isinstance(_resolve(spec, v), dict) and _resolve(spec, v).get("deprecated") is True)
    return names


def _resolve_sdk_references(inventory: dict, operations: dict[str, tuple[str, str]]) -> tuple[dict, dict]:
    """Fill method/path for SDK calls from the compared spec's SDK metadata."""
    references, mapped, unmapped = [], 0, 0
    for ref in inventory.get("references", []):
        if ref.get("kind") == "sdk_endpoint_call" and ref.get("sdk_call"):
            if ref["sdk_call"] in operations:
                method, path = operations[ref["sdk_call"]]
                ref = {**ref, "method": method, "path": path, "mapping_source": "spec_sdk_metadata"}
                mapped += 1
            elif ref.get("path"):
                ref = {**ref, "mapping_source": "builtin"}
                mapped += 1
            else:
                unmapped += 1
        references.append(ref)
    coverage = {"mapped": mapped, "unmapped": unmapped, "spec_sdk_operations": len(operations)}
    if unmapped and not operations:
        coverage["hint"] = ("Neither spec carries Stripe's SDK metadata (x-stripeOperations), so SDK calls can't be mapped to endpoints. "
                            "Use Stripe's openapi/spec3.sdk.json, not spec3.json, for the baseline and the latest spec.")
    return {**inventory, "references": references}, coverage


def _path_matches(template: str, actual: str) -> bool:
    pattern = "^" + re.sub(r"\\\{[^/{}]+\\\}", "[^/]+", re.escape(template)) + "$"
    return bool(re.fullmatch(pattern, actual.rstrip("/") or "/"))


def _server_paths(spec: dict) -> dict[str, set[str]]:
    hosts: dict[str, set[str]] = {}
    for server in spec.get("servers", []):
        if isinstance(server, dict):
            parsed = urlparse(str(server.get("url", "")))
            if parsed.hostname:
                hosts.setdefault(parsed.hostname.lower(), set()).add(parsed.path.rstrip("/"))
    return hosts


def _impact(method: str, path: str, inventory: dict, server_paths: dict[str, set[str]], field_name: str | None = None) -> tuple[str, list[dict]]:
    matches = []
    for ref in inventory.get("references", []):
        if ref.get("kind") not in {"literal_http", "sdk_endpoint_call"}:
            continue
        bases = server_paths.get(ref.get("host"), set())
        if bases and ref.get("path") and (ref.get("method") in (None, method)) and any(_path_matches(base + path, ref["path"]) for base in bases):
            matches.append(ref)
    if matches:
        if field_name and any(field_name in ref.get("response_fields", []) for ref in matches):
            return "inferred_field_use_version_unknown", matches
        if field_name and all(ref.get("result_use") == "fields_read" for ref in matches):
            # Every matched call's result is read only through fields we can list, and none is this one.
            return "endpoint_match_field_not_read", matches
        if all(ref.get("method") is None for ref in matches):
            return "endpoint_match_method_and_version_unknown", matches
        return "endpoint_match_version_unknown", matches
    return ("unknown" if not server_paths or inventory.get("coverage") == "partial" else "not_matched_in_supported_scan"), []


def _nested_and_additive(add, method: str, path: str, baseline: dict, latest: dict, old_top: dict, new_top: dict) -> None:
    """Nested removals/type changes (breaking) and enum additions/new nullability (additive), below shared top-level properties."""
    old_tree, _ = _property_tree(baseline, old_top)
    new_tree, new_opaque = _property_tree(latest, new_top)
    top = lambda p: re.split(r"[.\[]", p, maxsplit=1)[0]
    parent = lambda p: p[:-2] if p.endswith("[]") else p.rsplit(".", 1)[0]
    removed = sorted(p for p in old_tree.keys() - new_tree.keys()
                     if ("." in p or p.endswith("[]")) and parent(p) in new_tree and parent(p) not in new_opaque)
    by_parent: dict[str, list[str]] = {}
    for item in removed:
        by_parent.setdefault(parent(item), []).append(item)
    for owner, gone in sorted(by_parent.items()):
        siblings = [p for p in old_tree if ("." in p or p.endswith("[]")) and parent(p) == owner]
        names = ", ".join(g[len(owner) + 1:] for g in gone[:8]) + ("…" if len(gone) > 8 else "")
        if len(gone) > 1 and len(gone) == len(siblings):
            add(method, path, "nested_response_property_removed", f"All {len(gone)} properties under {owner} removed (schema replaced): {names}", top(owner), nested=True)
        elif len(gone) > NESTED_GROUP_AT:
            # Usually one cause, such as a variant (bitcoin receiver, legacy source) dropped from a union.
            add(method, path, "nested_response_property_removed", f"{len(gone)} of {len(siblings)} properties under {owner} removed: {names}", top(owner), nested=True)
        else:
            for item in gone:
                add(method, path, "nested_response_property_removed", f"Response property {item} removed", top(item), nested=True)
    for item in sorted(old_tree.keys() & new_tree.keys()):
        old_types, new_types = _schema_types(baseline, old_tree[item]), _schema_types(latest, new_tree[item])
        nested = "." in item or item.endswith("[]")
        if nested and _type_change(old_types, new_types, new_tree[item], latest):
            add(method, path, "nested_response_property_type_changed", f"Response property {item} type changed: {'|'.join(sorted(old_types))} → {'|'.join(sorted(new_types))}", top(item), nested=True)
        if old_types and new_types and "null" in new_types and "null" not in old_types:
            add(method, path, "response_property_became_nullable", f"Response property {item} can now be null", top(item), severity="additive", nested=nested)
        old_enum, new_enum = _enum_values(baseline, old_tree[item]), _enum_values(latest, new_tree[item])
        if old_enum is not None and new_enum is not None and new_enum - old_enum:
            added = sorted(json.loads(v) for v in new_enum - old_enum)
            shown = ", ".join(str(v) for v in added[:5]) + ("…" if len(added) > 5 else "")
            add(method, path, "response_enum_value_added", f"Response property {item} has {len(added)} new value(s): {shown}", top(item), severity="additive", nested=nested)


def _typed_refs(inventory: dict, specs: list[dict]) -> list[tuple[str, str, dict]]:
    """(Stripe type, component schema, reference) for every field read on a Stripe-typed value or webhook payload."""
    types: dict[str, str] = {}
    events: dict[str, str] = {}
    for spec in specs:
        for name, key in sdk_types(spec).items():
            types.setdefault(name, key)
        for name, key in sdk_events(spec).items():
            events.setdefault(name, key)
    names = {}
    for name, key in types.items():
        names.setdefault(key, name)
    found = []
    for ref in inventory.get("references", []):
        if ref.get("kind") != "sdk_typed_value":
            continue
        if ref.get("webhook_events"):
            keys = {events.get(event) for event in ref["webhook_events"]}
            key = keys.pop() if len(keys) == 1 else None  # several objects: can't say which one is read
            name = names.get(key)
            ref = {**ref, "sdk_type": name}
        else:
            name = ref.get("sdk_type", "")
            key = types.get(name)
        if key and name:
            found.append((name, key, ref))
    return found


def _object_properties(spec: dict, key: str) -> dict[str, dict] | None:
    schemas = (spec.get("components") or {}).get("schemas") or {}
    props = _schema_properties(spec, schemas[key]) if key in schemas else OPEN
    return None if props == OPEN else props


def _typed_value_findings(findings: list[dict], baseline: dict, latest: dict, inventory: dict, baseline_hash: str, latest_hash: str, webhook: dict | None = None) -> None:
    """Removed properties read on values typed as a Stripe object (webhook payloads, objects passed between functions).

    webhook is the spec for the webhook endpoint's own API version, when known. Payloads are then compared from
    that version to the latest one, and against the version the code is written for (webhook_property_missing).
    """
    webhook = webhook or {}
    refs = _typed_refs(inventory, [latest, baseline])
    if not refs:
        return
    by_field: dict[tuple[str, str, str, str], list[dict]] = {}
    for name, key, ref in refs:
        origin = ref.get("origin")
        bases = [baseline] if not webhook or origin != "webhook" else []
        latests = [latest] if bases else []
        if webhook and origin in {"webhook", "webhook_parameter"}:
            sent_spec = _apply_known_removals(baseline, webhook["spec"])[0]
            bases.append(sent_spec)
            latests.append(_apply_known_removals(webhook["spec"], latest)[0])
            code = _object_properties(_apply_known_removals(webhook["spec"], baseline)[0], key)
            sent = _object_properties(sent_spec, key)
            if code is not None and sent is not None:
                for field in ref.get("response_fields", []):
                    if field in code and field not in sent:
                        by_field.setdefault(("webhook_property_missing", name, key, field), []).append(ref)
        for old, new in zip(bases, latests):
            old_props, new_props = _object_properties(old, key), _object_properties(new, key)
            if old_props is None or new_props is None:
                continue
            for field in ref.get("response_fields", []):
                hits = by_field.setdefault(("object_property_removed", name, key, field), [])
                if field in old_props and field not in new_props and ref not in hits:
                    hits.append(ref)
    for (rule, type_name, key, field), matched in sorted(by_field.items()):
        if not matched:
            continue
        if rule == "webhook_property_missing":
            method, applicability = "WEBHOOK", "inferred_field_use_webhook_version"
            detail = f"Property {field} isn't on {key} in webhook payloads sent as {webhook['version']}; the code is written for {(baseline.get('info') or {}).get('version')}"
        else:
            method, applicability = "TYPE", "inferred_field_use_version_unknown"
            detail = f"Property {field} removed from {key}"
        digest = _digest(f"{baseline_hash}:{latest_hash}:{method}:Stripe.{type_name}:{rule}:{detail}".encode())[:16]
        findings.append({
            "id": digest, "method": method, "path": f"Stripe.{type_name}", "rule": rule,
            "detail": detail, "severity": "potential_breaking", "evidence": "contract_detected",
            "applicability": applicability, "references": sorted(matched, key=lambda r: (r["file"], r["line"])),
            "verification": "not_run", "baseline_sha256": baseline_hash, "latest_sha256": latest_hash,
        })


# Fields Stripe's changelog says were removed, but that spec3.sdk.json still lists (the SDK spec keeps some
# fields the public spec3.json drops). Each entry: (schema, property, API version that removed it, source).
KNOWN_REMOVALS = (
    ("invoice", "subscription", "2025-03-31.basil",
     "https://docs.stripe.com/changelog/basil/2025-03-31/adds-new-parent-field-to-invoicing-objects"),
)


def _version_date(spec: dict) -> str | None:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", str((spec.get("info") or {}).get("version") or ""))
    return match.group(1) if match else None


def _apply_known_removals(baseline: dict, latest: dict) -> tuple[dict, list[dict]]:
    """Drop KNOWN_REMOVALS from a copy of the latest spec when the comparison crosses the removing version."""
    old_date, new_date = _version_date(baseline), _version_date(latest)
    if not old_date or not new_date:
        return latest, []
    old_schemas = (baseline.get("components") or {}).get("schemas") or {}
    new_schemas = (latest.get("components") or {}).get("schemas") or {}
    applied, patched = [], {}
    for schema, prop, version, source in KNOWN_REMOVALS:
        if not old_date < version[:10] <= new_date:
            continue
        if prop not in ((old_schemas.get(schema) or {}).get("properties") or {}):
            continue
        current = patched.get(schema, new_schemas.get(schema))
        if not isinstance(current, dict) or prop not in (current.get("properties") or {}):
            continue
        properties = {k: v for k, v in current["properties"].items() if k != prop}
        patched[schema] = {**current, "properties": properties}
        if "required" in current:
            patched[schema]["required"] = [r for r in current["required"] if r != prop]
        applied.append({"schema": schema, "property": prop, "removed_in": version, "source": source})
    if not applied:
        return latest, []
    components = {**(latest.get("components") or {}), "schemas": {**new_schemas, **patched}}
    return {**latest, "components": components}, applied


def compare_specs(baseline: dict, latest: dict, inventory: dict, baseline_hash: str, latest_hash: str, *, include_existing_deprecations: bool = False, include_unread_additive: bool = False, webhook: dict | None = None) -> dict:
    latest, known_removals = _apply_known_removals(baseline, latest)
    old_ops, new_ops = _operations(baseline), _operations(latest)
    sdk_ops = sdk_operations(latest)
    for chain, target in sdk_operations(baseline).items():
        sdk_ops.setdefault(chain, target)
    inventory, sdk_coverage = _resolve_sdk_references(inventory, sdk_ops)
    server_paths = _server_paths(baseline)
    for host, bases in _server_paths(latest).items():
        server_paths.setdefault(host, set()).update(bases)
    new_by_shape: dict[tuple[str, str], list[dict]] = {}
    for (method, path), operation in new_ops.items():
        new_by_shape.setdefault((method, re.sub(r"\{[^/{}]+\}", "{}", path)), []).append(operation)
    findings = []

    def add(method: str, path: str, rule: str, detail: str, field_name: str | None = None, severity: str = "potential_breaking", nested: bool = False):
        applicability, refs = _impact(method, path, inventory, server_paths, field_name)
        if nested and applicability.startswith("inferred_field_use"):
            # Only top-level reads are tracked: reading "data" or "customer" says nothing about data[].x.y.
            applicability = "endpoint_match_version_unknown"
        key = f"{baseline_hash}:{latest_hash}:{method}:{path}:{rule}:{detail}".encode()
        findings.append({
            "id": _digest(key)[:16], "method": method, "path": path, "rule": rule,
            "detail": detail, "severity": severity, "evidence": {"deprecation": "contract_deprecation", "additive": "contract_additive"}.get(severity, "contract_detected"),
            "applicability": applicability, "references": refs,
            "verification": "not_run", "baseline_sha256": baseline_hash, "latest_sha256": latest_hash,
        })

    for (method, path), old in sorted(old_ops.items()):
        new = new_ops.get((method, path))
        if new is None:
            same_route = new_by_shape.get((method, re.sub(r"\{[^/{}]+\}", "{}", path)), [])
            new = same_route[0] if len(same_route) == 1 else None
        if new is None:
            add(method, path, "operation_removed", f"{method} {path} removed")
            continue
        for location, name in sorted(_required_parameters(latest, new) - _required_parameters(baseline, old)):
            add(method, path, "required_parameter_added", f"Required {location} parameter {name} added")
        for name in sorted(_required_body_properties(latest, new) - _required_body_properties(baseline, old)):
            add(method, path, "required_body_property_added", f"Required request property {name} added")
        old_props, new_props = _response_properties(baseline, old), _response_properties(latest, new)
        if old_props == OPEN or new_props == OPEN:
            old_props, new_props = {}, {}  # can't list one side: say nothing rather than guess
        removed = sorted(old_props.keys() - new_props.keys())
        if removed and len(removed) == len(old_props) and len(removed) > 1:
            # One cause, one finding: the whole response object was replaced.
            add(method, path, "response_property_removed", f"All {len(removed)} top-level response properties removed (response schema replaced): {', '.join(removed[:8])}{'…' if len(removed) > 8 else ''}")
        else:
            for name in removed:
                add(method, path, "response_property_removed", f"Response property {name} removed", name)
        for name in sorted(old_props.keys() & new_props.keys()):
            old_types, new_types = _schema_types(baseline, old_props[name]), _schema_types(latest, new_props[name])
            if _type_change(old_types, new_types, new_props[name], latest):
                add(method, path, "response_property_type_changed", f"Response property {name} type changed: {'|'.join(sorted(old_types))} → {'|'.join(sorted(new_types))}", name)
        _nested_and_additive(add, method, path, baseline, latest, {k: v for k, v in old_props.items() if k in new_props}, {k: v for k, v in new_props.items() if k in old_props})
        # Deprecations: signals that a change is coming, reported separately from breaking changes.
        def newly(old_flag: bool, new_flag: bool) -> str | None:
            if new_flag and not old_flag:
                return "newly"
            if new_flag and include_existing_deprecations:
                return "still"
            return None
        state = newly(old.get("deprecated") is True, new.get("deprecated") is True)
        if state:
            add(method, path, "operation_deprecated", f"{method} {path} is {'newly ' if state == 'newly' else ''}marked deprecated", severity="deprecation")
        old_params, new_params = _deprecated_parameters(baseline, old), _deprecated_parameters(latest, new)
        for location, name in sorted(new_params):
            state = newly((location, name) in old_params, True)
            if state:
                add(method, path, "parameter_deprecated", f"{location} parameter {name} is {'newly ' if state == 'newly' else ''}marked deprecated", severity="deprecation")
        old_body, new_body = _deprecated_body_properties(baseline, old), _deprecated_body_properties(latest, new)
        for name in sorted(new_body):
            state = newly(name in old_body, True)
            if state:
                add(method, path, "request_property_deprecated", f"Request property {name} is {'newly ' if state == 'newly' else ''}marked deprecated", severity="deprecation")
        for name in sorted(old_props.keys() & new_props.keys()):
            state = newly(_resolve(baseline, old_props[name]).get("deprecated") is True, _resolve(latest, new_props[name]).get("deprecated") is True)
            if state:
                add(method, path, "response_property_deprecated", f"Response property {name} is {'newly ' if state == 'newly' else ''}marked deprecated", name, severity="deprecation")
    _typed_value_findings(findings, baseline, latest, inventory, baseline_hash, latest_hash, webhook)
    unread_additive = [f for f in findings if f["severity"] == "additive" and not f["applicability"].startswith("inferred_field_use")]
    if not include_unread_additive:
        # Providers add enum values and nullability constantly; they only matter where code reads the field.
        findings = [f for f in findings if f not in unread_additive]
    findings.sort(key=lambda f: (bool(f["references"]) is False, f["path"], f["method"], f["rule"], f["detail"]))
    return {
        "schema_version": 1,
        "status": "changes_detected" if any(f["severity"] == "potential_breaking" for f in findings) else ("deprecations_detected" if any(f["severity"] == "deprecation" for f in findings) else ("additive_changes_detected" if findings else "no_supported_breaking_changes_detected")),
        "summary": _summary(findings),
        "source": {"baseline_sha256": baseline_hash, "latest_sha256": latest_hash, "server_hosts": sorted(server_paths)},
        "coverage": {"inventory": inventory.get("coverage", "unknown"), "rules": ["operation removed", "required parameter added", "required request property added", "response property removed", "response property type changed", "nested response property removed", "nested response property type changed", "object property removed (Stripe-typed values)", "webhook property missing (Stripe webhook version differs from the code's)"], "additive_rules": ["response enum value added", "response property became nullable"], "additive_reported": "all" if include_unread_additive else "only where code reads the field", "additive_hidden": 0 if include_unread_additive else len(unread_additive), "nested_depth": MAX_NESTED_DEPTH, "deprecation_rules": ["operation deprecated", "parameter deprecated", "request property deprecated", "response property deprecated"], "include_existing_deprecations": include_existing_deprecations, "sdk_calls": sdk_coverage, "known_removals_applied": known_removals, "limits": ["OpenAPI 3.x with internal JSON Pointer $ref only", "JSON response properties to 3 levels below the top", "simple local fetch/axios field flow is inferred, not proven", "no behavioral or runtime verification", "API version applicability is not evaluated", "webhook payload versions are checked only when given or set in code"]},
        "findings": findings,
    }


def _summary(findings: list[dict]) -> str:
    count = lambda severity, matched=False: sum(f["severity"] == severity and (bool(f["references"]) or not matched) for f in findings)
    return (f"{count('potential_breaking')} potential breaking change(s), {count('additive')} additive change(s) and {count('deprecation')} deprecation(s) in supported rules; "
            f"{count('potential_breaking', True)} breaking, {count('additive', True)} additive and {count('deprecation', True)} deprecation finding(s) match code")


def baseline_path(root: Path, name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        raise SpakonaError("invalid_name", "Baseline name must be 1–64 letters, numbers, underscores, or hyphens")
    root = root.resolve(strict=True)
    target = root / STATE_DIR / "baselines" / f"{name}.json"
    if not target.resolve(strict=False).is_relative_to(root):
        raise SpakonaError("permission_denied", "Baseline path escapes the repository root")
    return target


def _is_url(value: object) -> bool:
    return isinstance(value, str) and value.startswith(("https://", "http://"))


def _provider_record(root: Path, provider_id: str) -> dict:
    for item in load_providers(root):
        if item["id"] == provider_id:
            return item
    raise SpakonaError("unknown_provider", f"No provider '{provider_id}' in {STATE_DIR}/{PROVIDERS_DIR}/")


def resolve_spec(root: Path, value: str | Path, *, offline: bool = False) -> tuple[Path, dict]:
    """A local spec path, or an https URL pulled into .spakona/cache. Returns (path, source info)."""
    if _is_url(value):
        try:
            path, meta = fetch_spec(root.resolve(strict=True) / STATE_DIR, str(value), limit=MAX_SPEC_BYTES, offline=offline)
        except FetchError as exc:
            raise SpakonaError(exc.code, str(exc)) from exc
        return path, {"source": str(value), "kind": "url", **{k: meta.get(k) for k in ("fetched_at", "checked_at", "sha256", "from_cache")}}
    return Path(value), {"source": str(value), "kind": "file"}


def latest_source(root: Path, latest: str | Path | None, provider: str | None, recorded_provider: str | None) -> str | Path:
    """Where the latest spec comes from: an explicit path/URL, else the provider's latest_spec_url."""
    if latest is not None:
        return latest
    provider_id = provider or recorded_provider
    if not provider_id:
        raise SpakonaError("no_latest_spec", "Pass --latest PATH|URL, or --provider ID whose definition sets latest_spec_url")
    record = _provider_record(root, provider_id)
    if not record.get("latest_spec_url"):
        raise SpakonaError("no_latest_spec", f"Provider '{provider_id}' has no latest_spec_url; add one or pass --latest")
    return record["latest_spec_url"]


# Keys whose children are names chosen by the spec author (a property called "description", a
# schema called "summary"), never documentation: compaction leaves their keys alone.
NAME_MAPS = {"properties", "patternProperties", "schemas", "parameters", "responses", "requestBodies", "headers", "examples", "securitySchemes",
             "links", "callbacks", "pathItems", "paths", "webhooks", "content", "variables", "mapping", "definitions", "$defs", "encoding"}
DOC_KEYS = {"description", "summary", "example", "examples", "externalDocs"}


def compact_spec(value: object, parent: str | None = None) -> object:
    """The spec without documentation-only keys: what comparison needs, a fraction of the size."""
    if isinstance(value, dict):
        keep_all = parent in NAME_MAPS
        return {k: compact_spec(v, k) for k, v in value.items() if keep_all or k not in DOC_KEYS}
    if isinstance(value, list):
        return [compact_spec(v, None) for v in value]
    return value


def _repo_relative(root: Path, path: Path) -> str | None:
    try:
        return path.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
    except ValueError:
        return None


def save_baseline(root: Path, name: str, spec_path: str | Path, *, replace: bool = False, provider: str | None = None, offline: bool = False, embed: bool = False, extra: dict | None = None) -> dict:
    """Record the contract a check compares against.

    A spec from an https:// URL is stored by reference: the URL and the document's sha256, a few
    hundred bytes to commit. Check pulls it again (or uses the cache) and refuses a document whose
    hash differs, so the URL should be pinned to a tag or commit. A local file can change after the
    baseline is taken, so its contents are embedded, compacted to what comparison needs; only its
    path relative to the repository is kept, never an absolute path. embed=True embeds a URL spec too.
    """
    if provider:
        _provider_record(root, provider)
    target = baseline_path(root, name)
    if target.exists() and not replace:
        raise SpakonaError("baseline_exists", "Baseline exists; use explicit replacement to advance it")
    local, source = resolve_spec(root, spec_path, offline=offline)
    spec, source_hash = load_spec(local)
    if source["kind"] == "url":
        shown = source["source"]
    else:
        relative = _repo_relative(root, Path(local))
        shown = relative or Path(local).name
    record = {"schema_version": 2, "created_at": _utc_now(), "source": shown, "source_kind": source["kind"], "source_sha256": source_hash,
              "info_version": (spec.get("info") or {}).get("version"), **(extra or {})}
    if source["kind"] != "url" or embed:
        record["spec"] = compact_spec(spec)
        record["spec_compacted"] = True
    if provider:
        record["provider"] = provider
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":")) if "spec" in record
               else json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".baseline-", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if target.exists():
            archive = target.with_name(f"{name}-{_utc_now().replace(':', '-')}.json")
            shutil.copy2(target, archive)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    result = {"status": "baseline_saved", "name": name, "path": str(target), "source": shown, "source_sha256": source_hash, "provider": provider,
              "stored": "embedded" if "spec" in record else "reference", "bytes": len(payload)}
    if "spec" in record and len(payload) > 1024 * 1024 and source["kind"] != "url":
        result["warnings"] = [f"Embedded the spec ({len(payload) / 1024 / 1024:.1f} MB). Save from the spec's https:// URL, pinned to a tag or commit, to store a small reference instead."]
    return result


def _baseline_spec(root: Path, record: dict, offline: bool) -> dict:
    """The baseline's spec: embedded (any schema version), or pulled from its URL and checked against the recorded hash."""
    if isinstance(record.get("spec"), dict):
        return record["spec"]
    source = record.get("source")
    if record.get("source_kind") != "url" or not _is_url(source):
        raise SpakonaError("invalid_baseline", "Baseline has neither an embedded spec nor a spec URL")
    try:
        # A cached copy with the right hash avoids the network; otherwise pull it.
        local, _ = fetch_spec(root.resolve(strict=True) / STATE_DIR, source, limit=MAX_SPEC_BYTES, offline=True)
        spec, digest = load_spec(local)
    except (FetchError, SpakonaError):
        spec, digest = None, None
    if digest != record["source_sha256"] and not offline:
        try:
            local, _ = fetch_spec(root.resolve(strict=True) / STATE_DIR, source, limit=MAX_SPEC_BYTES)
        except FetchError as exc:
            raise SpakonaError(exc.code, f"Baseline spec: {exc}") from exc
        spec, digest = load_spec(local)
    if spec is None:
        raise SpakonaError("not_cached", f"--offline: no cached copy of the baseline spec {source}; run once without --offline")
    if digest != record["source_sha256"]:
        raise SpakonaError("baseline_source_changed", f"The document at {source} no longer matches the baseline (sha256 {record['source_sha256'][:12]}…, now {digest[:12]}…). "
                           "Save the baseline from a URL pinned to a tag or commit, or with --embed.")
    return spec


def _slug(text: str) -> str:
    words = [w for w in re.sub(r"[^a-z0-9]+", "-", text.lower()).split("-") if w]
    while len(words) > 1 and re.fullmatch(r"api|apis|rest|openapi|spec|v\d+", words[-1]):
        words.pop()
    return "-".join(words)[:64].strip("-_") or "provider"


def _spec_hosts(spec: dict) -> tuple[list[str], list[str]]:
    """Absolute server hostnames (server variables filled with their defaults), plus warnings."""
    hosts, warnings = [], []
    for server in spec.get("servers") or []:
        if not isinstance(server, dict) or not isinstance(server.get("url"), str):
            continue
        url = server["url"]
        for name, variable in (server.get("variables") or {}).items():
            if isinstance(variable, dict) and isinstance(variable.get("default"), str):
                url = url.replace("{" + name + "}", variable["default"])
        host = (urlparse(url).hostname or "").lower()
        if not host:
            warnings.append(f"Skipped relative server URL {server['url']}: add api_hosts by hand")
        elif "{" in host or not HOSTNAME.fullmatch(host):
            warnings.append(f"Skipped server URL {server['url']}: host isn't a plain hostname")
        elif host not in hosts:
            hosts.append(host)
    return hosts, warnings


def init_provider(root: Path, spec: str | Path, *, provider_id: str | None = None, name: str | None = None, sdk_packages: list[str] | None = None,
                  latest_spec_url: str | None = None, baseline: str | None = None, force: bool = False, offline: bool = False) -> dict:
    """Write .spakona/providers/<id>.json from an OpenAPI document; optionally save it as a baseline too.

    Hosts come from the document's servers. SDK package names can't be read from a spec, so pass them.
    An https:// spec URL is also used as latest_spec_url unless one is given.
    """
    root = root.resolve(strict=True)
    local, source = resolve_spec(root, spec, offline=offline)
    document, _ = load_spec(local)
    info = document.get("info") or {}
    title = info.get("title") if isinstance(info.get("title"), str) and info["title"].strip() else None
    provider_id = provider_id or _slug(name or title or "provider")
    if not PROVIDER_ID.fullmatch(provider_id):
        raise SpakonaError("invalid_provider", "id must be 1-64 lowercase letters, digits, '_' or '-'")
    hosts, warnings = _spec_hosts(document)
    packages = sorted(set(sdk_packages or []))
    if not hosts and not packages:
        raise SpakonaError("invalid_provider", "The spec lists no absolute server URL; pass --sdk-package or add api_hosts by hand")
    record = {"schema_version": 1, "id": provider_id, "name": name or title or provider_id, "api_hosts": hosts, "sdk_packages": packages,
              "contract_source": str(source["source"])}
    latest = latest_spec_url or (str(spec) if source["kind"] == "url" else None)
    if latest:
        record["latest_spec_url"] = latest
    else:
        warnings.append("No latest_spec_url: check will need --latest until you add one")
    directory = providers_dir(root)
    target = directory / f"{provider_id}.json"
    if target.exists() and not force:
        raise SpakonaError("provider_exists", f"{target.relative_to(root)} exists; pass --force to overwrite")
    directory.mkdir(parents=True, exist_ok=True)
    previous = target.read_bytes() if target.exists() else None
    target.write_text(json.dumps(record, indent=2) + "\n")
    try:
        load_providers(root)  # validates the new file against the others (hosts/packages claimed twice, etc.)
    except SpakonaError:
        if previous is None:
            target.unlink()
        else:
            target.write_bytes(previous)
        raise
    result = {"status": "provider_saved", "provider": record, "path": str(target), "warnings": warnings}
    if baseline:
        result["baseline"] = save_baseline(root, baseline, spec, provider=provider_id, offline=True if source["kind"] == "url" else offline)
    name_hint = baseline or provider_id
    result["next_steps"] = ([] if baseline else [f"spakona baseline --name {name_hint} --provider {provider_id} --spec <spec for the API version you're pinned to>"]) + [
        "spakona scan --text",
        f"spakona check --name {name_hint}" + ("" if latest else " --latest <newer spec>") + " --fail-on-match",
    ]
    return result


# Files searched for a removed field's name before a passed-on result is held back. TS/JS is matched as
# code (property access, quoted key, object key); other code and template files by plain word.
NAME_CODE_SUFFIXES = SOURCE_SUFFIXES | {".js", ".jsx", ".mjs", ".cjs"}
NAME_WORD_SUFFIXES = {".vue", ".svelte", ".astro", ".html", ".hbs", ".ejs", ".liquid", ".erb", ".sql", ".prisma", ".graphql", ".gql",
                      ".py", ".rb", ".go", ".php", ".java", ".kt", ".cs", ".rs", ".ex", ".exs"}
NOT_NAMED = "endpoint_match_field_not_named"


def _named_fields(root: Path, names: set[str]) -> set[str]:
    """Which of these field names appear anywhere in the repository's code (comments excluded for TS/JS)."""
    if not names:
        return set()
    alternatives = "|".join(sorted(map(re.escape, names), key=len, reverse=True))
    code = re.compile(rf"\.\s*({alternatives})(?![\w$])|['\"`]({alternatives})['\"`]|[{{,]\s*({alternatives})\s*(?=[,}}:=(])")
    word = re.compile(rf"(?<![\w$])({alternatives})(?![\w$])")
    found: set[str] = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED and not (Path(directory) / d).is_symlink())
        for filename in files:
            path = Path(directory) / filename
            suffix = path.suffix
            if (suffix not in NAME_CODE_SUFFIXES and suffix not in NAME_WORD_SUFFIXES) or path.is_symlink():
                continue
            try:
                text = _read_bounded(path, MAX_SPEC_BYTES).decode("utf-8", errors="replace")
            except (SpakonaError, OSError):
                return set(names)  # can't read it, so can't rule anything out
            pattern = code if suffix in NAME_CODE_SUFFIXES else word
            if suffix in NAME_CODE_SUFFIXES and len(text) <= MAX_SOURCE_BYTES:
                text = _without_comments(text)
            elif suffix in NAME_CODE_SUFFIXES:
                pattern = word  # too big to strip comments cheaply: match any mention
            for match in pattern.finditer(text):
                found.add(next(g for g in match.groups() if g))
            if found >= names:
                return found
    return found


def hold_back_unnamed(result: dict, repo: Path) -> None:
    """Hold back field findings whose only matches pass the result on, when no code names the field.

    A result that is stored, returned or handed to another function can still be read later, but
    only by code that names the field (sub.discount, sub["discount"], { discount }). When nothing in
    the repository names it, the finding is held back (listed, not gating) instead of gating CI.
    Reads by name from code outside the repository, or by key iteration, are not seen.
    """
    candidates = [f for f in result["findings"]
                  if f["severity"] == "potential_breaking" and f["rule"] in {"response_property_removed", "response_property_type_changed"}
                  and f["references"] and f["applicability"] in {"endpoint_match_version_unknown", "endpoint_match_method_and_version_unknown"}]
    names = {_field_of(f) for f in candidates} - {None}
    named = _named_fields(repo, names)
    for finding in candidates:
        field = _field_of(finding)
        if field and field not in named:
            finding["applicability"] = NOT_NAMED
    result.setdefault("coverage", {})["unnamed_field_check"] = "TS/JS and template/SQL/server files in the repository; code outside it and key iteration are not seen"


def _field_of(finding: dict) -> str | None:
    match = re.match(r"Response property ([\w$]+) (?:removed|type changed)", finding["detail"])
    return match.group(1) if match else None


def _webhook_version(root: Path, record: dict, inventory: dict, override: str | None, offline: bool) -> tuple[dict | None, dict | None]:
    """The API version Stripe sends this code's webhooks in: (its spec, what to report), or (None, ...) when unknown.

    It's a setting on the webhook endpoint in Stripe, not in the code, so it comes from --webhook-version, from the
    baseline (init stripe --webhook-version), or from code that creates the endpoint with an api_version.
    """
    from .stripe_setup import require_spec_url, webhook_record

    facts = inventory.get("stripe_webhooks") or {}
    reads = sum(r.get("kind") == "sdk_typed_value" and "origin" in r for r in inventory.get("references", []))
    report = {"handlers": facts.get("handlers", []), "payload_reads": reads, "version": None, "version_source": None}
    saved = record.get("webhook")
    if override:
        require_spec_url(override)
        entry, source = webhook_record(root, override, offline=offline), "--webhook-version"
    elif isinstance(saved, dict):
        entry, source = saved, "baseline"
    else:
        if not facts.get("handlers") and not reads:
            return None, None
        created = {item["version"] for item in facts.get("endpoint_versions", [])}
        if len(created) != 1:
            return None, report
        where = facts["endpoint_versions"][0]
        try:
            entry, source = webhook_record(root, created.pop(), offline=offline), f"{where['file']}:{where['line']}"
        except SpakonaError as exc:
            return None, {**report, "note": str(exc)}
    spec = _baseline_spec(root, entry, offline)
    return {"version": entry["version"], "spec": spec}, {**report, "version": entry["version"], "version_source": source}


def check_changes(root: Path, name: str, latest: str | Path | None = None, *, provider: str | None = None, offline: bool = False, repo: Path | None = None, include_existing_deprecations: bool = False, include_unread_additive: bool = False, webhook_version: str | None = None) -> dict:
    target = baseline_path(root, name)
    try:
        record = json.loads(_read_bounded(target, MAX_SPEC_BYTES))
    except (json.JSONDecodeError, KeyError) as exc:
        raise SpakonaError("invalid_baseline", f"Invalid baseline {target}: {exc}") from exc
    if not isinstance(record, dict) or not isinstance(record.get("source_sha256"), str) or not (isinstance(record.get("spec"), dict) or record.get("source_kind") == "url"):
        raise SpakonaError("invalid_baseline", "Baseline record is missing required fields")
    baseline_spec = _baseline_spec(root, record, offline)
    latest_path, latest_info = resolve_spec(root, latest_source(root, latest, provider, record.get("provider")), offline=offline)
    latest_spec, latest_hash = load_spec(latest_path)
    inventory = scan_repository(repo or root)
    webhook, webhook_report = _webhook_version(root, record, inventory, webhook_version, offline)
    inventory["confirmation"] = "unconfirmed"
    confirmation_path = (repo or root).resolve(strict=True) / STATE_DIR / "inventory.json"
    if confirmation_path.exists():
        if not confirmation_path.resolve(strict=True).is_relative_to((repo or root).resolve(strict=True)):
            raise SpakonaError("permission_denied", "Inventory path escapes the repository root")
        try:
            prior = json.loads(_read_bounded(confirmation_path, MAX_SPEC_BYTES))
            inventory["confirmation"] = "confirmed" if prior.get("inventory", {}).get("scan_id") == inventory["scan_id"] else "stale"
        except (json.JSONDecodeError, AttributeError):
            inventory["confirmation"] = "invalid_saved_inventory"
    result = compare_specs(baseline_spec, latest_spec, inventory, record["source_sha256"], latest_hash, include_existing_deprecations=include_existing_deprecations, include_unread_additive=include_unread_additive, webhook=webhook)
    if webhook_report:
        result["webhooks"] = {**webhook_report, "code_version": (baseline_spec.get("info") or {}).get("version")}
    hold_back_unnamed(result, (repo or root).resolve(strict=True))
    result.update({"baseline": {"name": name, "created_at": record.get("created_at"), "source": record.get("source"), "provider": record.get("provider")},
                   "latest": {**latest_info, "info_version": (latest_spec.get("info") or {}).get("version"), "observed_at": _utc_now()}, "inventory": inventory})
    return result


MIGRATION_GUIDANCE = {
    "operation_removed": "Find the provider's replacement operation and update this call; verify equivalent authorization, response handling, and error behavior.",
    "required_parameter_added": "Supply the new required parameter from an approved source; check validation and all call sites.",
    "required_body_property_added": "Supply the new required request property; confirm its business meaning before choosing a value.",
    "response_property_removed": "Find consumers of this response property and follow the provider's documented replacement or fallback.",
    "response_property_type_changed": "Update parsing and type assumptions; test the actual values returned by the relevant API version.",
    "nested_response_property_removed": "Find code that reads this nested property (often through an expanded or listed object) and follow the provider's replacement.",
    "nested_response_property_type_changed": "Update parsing of this nested property; test the values the relevant API version returns.",
    "response_enum_value_added": "Check switch statements, exhaustive type unions and lookups on this property: the new value(s) may fall through to a default or throw.",
    "response_property_became_nullable": "Guard reads of this property against null before using it.",
    "operation_deprecated": "Plan a move off this operation before it is removed; check the provider's documented replacement and timeline.",
    "parameter_deprecated": "Stop sending this parameter, or confirm the provider's replacement, before it is removed.",
    "request_property_deprecated": "Stop sending this request property, or confirm the provider's replacement, before it is removed.",
    "response_property_deprecated": "Stop relying on this response property; find the provider's replacement field before it is removed.",
    "object_property_removed": "Find where this typed object comes from (an API response, or a webhook event's data.object) and follow the provider's replacement field. Webhook payloads use the API version set on the webhook endpoint, not the SDK's apiVersion, so they can change on a different schedule.",
    "webhook_property_missing": "Your webhook endpoint sends payloads in a different API version from the one this code is written for, so this read is undefined today. Either create an endpoint on the code's version and switch over, or read the field that the endpoint's version sends. Check the endpoint's version in the Stripe Dashboard first.",
}


def explain_change(root: Path, name: str, latest: str | Path | None, finding_id: str, *, provider: str | None = None, offline: bool = False, webhook_version: str | None = None) -> dict:
    report = check_changes(root, name, latest, provider=provider, offline=offline, webhook_version=webhook_version)
    finding = next((item for item in report["findings"] if item["id"] == finding_id), None)
    if finding is None:
        raise SpakonaError("finding_not_found", "Finding is absent from this baseline/latest comparison")
    return {
        "schema_version": 1, "finding": finding,
        "migration_guidance": MIGRATION_GUIDANCE[finding["rule"]],
        "review": ["Confirm the provider's API-version applicability", "Inspect the cited call site and actual response-property consumption", "Run a relevant integration test or provider sandbox check"],
        "source": {"baseline": report["baseline"], "latest": report["latest"], **report["source"]},
        "inventory_confirmation": report["inventory"]["confirmation"],
        "verification": "not_run",
    }
