"""Stripe SDK call resolution: the one SDK adapter shipped with spakona.

Scanning finds calls such as ``stripe.customers.retrieve(...)`` on a value that is
known to be a Stripe client, including clients created in another module and
imported. It records the call chain (``customers.retrieve``) only. Comparison
later turns a chain into an HTTP method and path using the Stripe OpenAPI file
the user supplied (its ``x-stripeOperations`` metadata), so the mapping always
matches the spec version being compared.
"""

from __future__ import annotations

import posixpath
import re
from typing import Callable

IDENT = r"[A-Za-z_$][\w$]*"
VALUE_IMPORT = re.compile(r"\bimport\s+(?!type\b)(?:Stripe\b|\{[^}]*\bStripe\b[^}]*\})[^;]*?from\s*['\"]stripe['\"]|\brequire\s*\(\s*['\"]stripe['\"]\s*\)")
ANY_IMPORT = re.compile(r"\bimport\s+(?:type\s+)?(?:Stripe\b|\{[^}]*\bStripe\b[^}]*\}|\*\s+as\s+Stripe\b)[^;]*?from\s*['\"]stripe['\"]|\brequire\s*\(\s*['\"]stripe['\"]\s*\)")
NEW_BINDING = re.compile(rf"\b(?:const|let|var)\s+({IDENT})\s*(?::[^=;\n]+)?=(?!=)[^;=]{{0,200}}?\bnew\s+Stripe\s*\(")
NEW_ASSIGN = re.compile(rf"(?<![\w$.])({IDENT})\s*(?:\?\?=|\|\|=|=)\s*new\s+Stripe\s*\(")
NEW_THIS = re.compile(rf"\bthis\.({IDENT})\s*=\s*new\s+Stripe\s*\(")
ANNOTATION = re.compile(rf"(?<![\w$.])({IDENT})\s*[?!]?\s*:\s*Stripe\b(?![\w$.])")
IMPORT_STMT = re.compile(r"\bimport\s+(?!type\b)([\w$\s{},*]+?)\s+from\s*['\"]([^'\"]+)['\"]")
EXPORT_LIST = re.compile(r"\bexport\s*\{([^}]*)\}(?!\s*from)")
REEXPORT_LIST = re.compile(r"\bexport\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]")
REEXPORT_ALL = re.compile(r"\bexport\s*\*\s*from\s*['\"]([^'\"]+)['\"]")
FACTORY = re.compile(rf"\bexport\s+(default\s+)?(?:async\s+)?function\s*\*?\s*({IDENT})?\s*\(|\bexport\s+const\s+({IDENT})\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|{IDENT})\s*(?::[^=>]+)?=>")
SOURCE_EXTS = (".ts", ".tsx", ".mts", ".cts")
# Built-in fallback so the shipped example works without SDK metadata in the spec.
BUILTIN = {"customers.retrieve": ("GET", "/v1/customers/{customer}")}
MAX_REEXPORT_DEPTH = 3


class ModuleIndex:
    """Resolve import specifiers to repository files without reading tsconfig.

    Relative specifiers resolve exactly. Aliases and workspace packages
    (``@/lib/stripe``, ``@acme/lib/stripe``) resolve by path suffix and only when one
    file is the closest match; anything else stays unresolved.
    """

    def __init__(self, files: list[str]):
        self.modules: dict[str, str] = {}
        for file in sorted(files, key=lambda f: f.endswith(tuple("/index" + e for e in SOURCE_EXTS))):
            key = file.rsplit(".", 1)[0]
            if key.endswith("/index"):
                key = key[: -len("/index")]
            self.modules.setdefault(key, file)
        self.by_last: dict[str, list[str]] = {}
        for key in self.modules:
            self.by_last.setdefault(key.rsplit("/", 1)[-1], []).append(key)
        self._cache: dict[tuple[str, str], str | None] = {}

    def resolve(self, spec: str, importer: str) -> str | None:
        directory = posixpath.dirname(importer)
        cache_key = (spec, directory)
        if cache_key not in self._cache:
            self._cache[cache_key] = self._resolve(spec, directory)
        return self._cache[cache_key]

    def _resolve(self, spec: str, directory: str) -> str | None:
        if not spec or spec == "stripe":
            return None
        spec = re.sub(r"\.(?:m|c)?[jt]sx?$", "", spec)
        if spec.startswith("."):
            key = posixpath.normpath(posixpath.join(directory, spec))
            return self.modules.get(key) or (self.modules.get(key[: -len("/index")]) if key.endswith("/index") else None)
        segments = [s for s in spec.split("/") if s]
        for start in range(1, len(segments)):
            suffix = "/".join(segments[start:])
            candidates = [k for k in self.by_last.get(segments[-1], []) if k == suffix or k.endswith("/" + suffix)]
            if candidates:
                scored = sorted(((len(posixpath.commonpath([directory or ".", k]) if directory else ""), k) for k in candidates), reverse=True)
                if len(scored) > 1 and scored[0][0] == scored[1][0]:
                    return None
                return self.modules[scored[0][1]]
        return None


class StripeResolver:
    def __init__(self, index: ModuleIndex, read_clean: Callable[[str], str | None]):
        self.index = index
        self.read_clean = read_clean
        self._exports: dict[str, dict[str, str]] = {}

    def exports(self, file: str, depth: int = 0) -> dict[str, str]:
        """Return {exported name: 'client' | 'factory'} for one module."""
        if file in self._exports:
            return self._exports[file]
        self._exports[file] = {}
        source = self.read_clean(file)
        if source is None or ("Stripe" not in source and "export" not in source):
            return {}
        found: dict[str, str] = {}
        if VALUE_IMPORT.search(source):
            bindings = {m.group(1) for m in NEW_BINDING.finditer(source)} | {m.group(1) for m in NEW_ASSIGN.finditer(source)}
            for name in bindings:
                if re.search(rf"\bexport\s+(?:const|let|var)\s+{re.escape(name)}\b", source):
                    found[name] = "client"
            for match in EXPORT_LIST.finditer(source):
                for local, exported in _pairs(match.group(1)):
                    if local in bindings:
                        found[exported] = "client"
            default = re.search(rf"\bexport\s+default\s+({IDENT})\s*;?\s*(?:\n|$)", source)
            if re.search(r"\bexport\s+default\s+new\s+Stripe\s*\(", source) or (default and default.group(1) in bindings):
                found["default"] = "client"
            for match in FACTORY.finditer(source):
                name = "default" if match.group(1) else (match.group(2) or match.group(3))
                if not name:
                    continue
                body = source[match.end(): match.end() + 3000]
                end = re.search(r"\n(?:export|function|const|let|var|class)\b", body)
                body = body[: end.start()] if end else body
                if re.search(r"\bnew\s+Stripe\s*\(", body) or any(re.search(rf"\breturn\b[^;\n]*(?<![\w$.]){re.escape(b)}\b", body) for b in bindings):
                    found.setdefault(name, "factory")
        if depth < MAX_REEXPORT_DEPTH:
            for match in REEXPORT_LIST.finditer(source):
                target = self.index.resolve(match.group(2), file)
                if target:
                    inner = self.exports(target, depth + 1)
                    for local, exported in _pairs(match.group(1)):
                        if local in inner:
                            found.setdefault(exported, inner[local])
            for match in REEXPORT_ALL.finditer(source):
                target = self.index.resolve(match.group(1), file)
                if target:
                    for name, kind in self.exports(target, depth + 1).items():
                        if name != "default":
                            found.setdefault(name, kind)
        self._exports[file] = found
        return found

    def calls(self, source: str, relative: str, provider: str | None) -> list[dict]:
        """Find Stripe SDK calls in one comment-stripped source file."""
        clients: dict[str, str] = {}
        factories: set[str] = set()
        if VALUE_IMPORT.search(source):
            for pattern in (NEW_BINDING, NEW_ASSIGN):
                for match in pattern.finditer(source):
                    clients.setdefault(match.group(1), "bounded_sdk_mapping")
            for match in NEW_THIS.finditer(source):
                clients.setdefault("this." + match.group(1), "bounded_sdk_mapping")
        if ANY_IMPORT.search(source):
            for match in ANNOTATION.finditer(source):
                clients.setdefault(match.group(1), "type_annotation_sdk_mapping")
                clients.setdefault("this." + match.group(1), "type_annotation_sdk_mapping")
        for match in IMPORT_STMT.finditer(source):
            clause, spec = match.group(1), match.group(2)
            if spec == "stripe" or not re.search(r"[A-Za-z_$]", clause):
                continue
            imported = _import_names(clause)
            if not any(re.search(rf"(?<![\w$.]){re.escape(local)}\s*(?:\.|\()", source[match.end():]) for _, local in imported):
                continue
            target = self.index.resolve(spec, relative)
            if not target:
                continue
            exports = self.exports(target)
            for exported, local in imported:
                kind = exports.get(exported)
                if kind == "client":
                    clients.setdefault(local, "cross_file_sdk_mapping")
                elif kind == "factory":
                    factories.add(local)
        for name, kind in self.exports(relative).items():
            if kind == "factory" and name != "default":
                factories.add(name)
        for factory in factories:
            pattern = rf"\b(?:const|let|var)\s+({IDENT})\s*(?::[^=;\n]+)?=\s*(?:await\s+)?{re.escape(factory)}\s*\("
            for match in re.finditer(pattern, source):
                clients.setdefault(match.group(1), "cross_file_sdk_mapping")
        dot = r"\s*\.\s*"
        prefixes = {dot.join(re.escape(part) for part in expr.split(".")): conf for expr, conf in clients.items()}
        prefixes.update({rf"{re.escape(f)}\s*\([^()]*\)": "cross_file_sdk_mapping" for f in factories})
        found: dict[tuple[int, str], dict] = {}
        for prefix, confidence in prefixes.items():
            pattern = re.compile(rf"(?<![\w$.]){prefix}\s*\.\s*({IDENT}(?:\s*\.\s*{IDENT}){{1,3}})\s*\(")
            for match in pattern.finditer(source):
                chain = re.sub(r"\s+", "", match.group(1))
                line = source.count("\n", 0, match.start()) + 1
                method, path = BUILTIN.get(chain, (None, None))
                fields, use = result_use(source, match.start(), match.end())
                found.setdefault((line, chain), {
                    "file": relative, "line": line, "kind": "sdk_endpoint_call", "provider": provider,
                    "package": "stripe", "sdk_call": chain, "host": "api.stripe.com",
                    "path": path, "method": method, "api_version": None,
                    "confidence": confidence, "response_fields": fields, "result_use": use,
                })
        return [found[key] for key in sorted(found)]


MAX_RESULT_SCOPE = 4000
BINDING = re.compile(r"\b(?:const|let|var)\s+(?:(" + IDENT + r")|\{([^{}]*)\})\s*(?::[^=;\n]+)?=\s*(?:await\s+)?$")


def _scope_tail(source: str, start: int) -> str:
    """Text from start to the end of the enclosing block, bounded."""
    depth, quote, escaped = 0, None, False
    end = min(len(source), start + MAX_RESULT_SCOPE)
    for index in range(start, end):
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
        elif char in "({[":
            depth += 1
        elif char in ")}]":
            depth -= 1
            if depth < 0:
                return source[start:index]
    return source[start:end]


def result_use(source: str, call_start: int, call_end: int) -> tuple[list[str], str]:
    """How the call's result is used, read conservatively.

    "fields_read": the result is bound to a name (or destructured) and, until the enclosing
    block ends, only read through plain property access; response_fields lists every field read.
    "unknown": anything else (not bound, returned, passed on, spread, reassigned, scope too long).
    """
    prefix = source[max(0, call_start - 200):call_start]
    # Allow the client expression itself (e.g. "this.stripe" or "getStripe()") between binding and call.
    head = re.sub(r"(?:" + IDENT + r"(?:\s*\([^()]*\))?\s*\.\s*)*$", "", prefix)
    binding = BINDING.search(head)
    if not binding:
        return [], "unknown"
    args = _scope_tail(source, call_end)  # the call's own arguments, up to its closing paren
    if len(args) >= MAX_RESULT_SCOPE:
        return [], "unknown"
    tail = _scope_tail(source, call_end + len(args) + 1)
    if len(tail) >= MAX_RESULT_SCOPE:
        return [], "unknown"
    if binding.group(2) is not None:
        names = []
        for part in binding.group(2).split(","):
            part = part.strip()
            if not part:
                continue
            key = part.split(":", 1)[0].split("=", 1)[0].strip()
            if key.startswith("...") or not re.fullmatch(IDENT, key):
                return [], "unknown"
            names.append(key)
        return sorted(set(names)), "fields_read"
    name = re.escape(binding.group(1))
    uses = list(re.finditer(rf"(?<![\w$]){name}(?![\w$])", tail))
    fields = set()
    for use in uses:
        before = tail[max(0, use.start() - 3):use.start()]
        if before.endswith(".") and not before.endswith("..."):
            continue  # someone else's property with the same name, e.g. other.sub
        after = tail[use.end():use.end() + 80]
        access = re.match(r"\s*\??\.\s*(" + IDENT + r")", after)
        if access:
            fields.add(access.group(1))
            continue
        bracket = re.match(r"\s*\??\.?\[\s*['\"]([^'\"]+)['\"]\s*\]", after)
        if bracket:
            fields.add(bracket.group(1))
            continue
        return [], "unknown"
    return sorted(fields), "fields_read"


def _pairs(body: str) -> list[tuple[str, str]]:
    pairs = []
    for part in body.split(","):
        bits = [b.strip() for b in re.split(r"\s+as\s+", part.strip())]
        if bits and bits[0]:
            pairs.append((bits[0].removeprefix("type ").strip(), bits[-1].removeprefix("type ").strip()))
    return pairs


def _import_names(clause: str) -> list[tuple[str, str]]:
    """Return (exported name, local name) pairs for an import clause."""
    names = []
    braces = re.search(r"\{([^}]*)\}", clause)
    if braces:
        names.extend((exported, local) for exported, local in _pairs(braces.group(1)) if not exported.startswith("type "))
    head = clause.split("{", 1)[0].strip().rstrip(",").strip()
    if head and not head.startswith("*") and re.fullmatch(IDENT, head):
        names.append(("default", head))
    return names


def _lower_first(name: str) -> str:
    return name[:1].lower() + name[1:]


def _camel(snake: str) -> str:
    parts = snake.split("_")
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def _plural(word: str) -> str:
    if word.endswith("s"):
        return word
    if word.endswith(("x", "ch", "sh")):
        return word + "es"
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def sdk_operations(spec: dict) -> dict[str, tuple[str, str]]:
    """Derive stripe-node call chains from a Stripe OpenAPI file's SDK metadata.

    Uses ``x-stripeResource`` and ``x-stripeOperations`` (present in Stripe's
    ``openapi.spec3.sdk.json``). Sub-resource methods that stripe-node folds into a
    parent (for example ``customers.createTaxId``) are not derived and stay unmapped.
    """
    operations: dict[str, tuple[str, str]] = {}
    schemas = spec.get("components", {}).get("schemas", {}) if isinstance(spec.get("components"), dict) else {}
    for schema in schemas.values() if isinstance(schemas, dict) else []:
        if not isinstance(schema, dict):
            continue
        resource = schema.get("x-stripeResource")
        if not isinstance(resource, dict) or not isinstance(resource.get("class_name"), str):
            continue
        package = ".".join(_lower_first(p) for p in str(resource.get("in_package") or "").split(".") if p)
        for operation in schema.get("x-stripeOperations") or []:
            if not isinstance(operation, dict) or operation.get("method_on") != "service":
                continue
            path, verb, name = operation.get("path"), operation.get("operation"), operation.get("method_name")
            if not all(isinstance(v, str) for v in (path, verb, name)):
                continue
            prefix = "testHelpers." if path.startswith("/v1/test_helpers/") else ""
            if package:
                prefix += package + "."
            method = _camel(name)
            method = {"delete": "del"}.get(method, method)
            operations.setdefault(f"{prefix}{_plural(_lower_first(resource['class_name']))}.{method}", (verb.upper(), path))
    return operations
