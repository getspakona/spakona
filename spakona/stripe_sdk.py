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

from .stripe_data import SDK_METHODS

IDENT = r"[A-Za-z_$][\w$]*"
VALUE_IMPORT = re.compile(r"\bimport\s+(?!type\b)(?:Stripe\b|\{[^}]*\bStripe\b[^}]*\})[^;]*?from\s*['\"]stripe['\"]|\brequire\s*\(\s*['\"]stripe['\"]\s*\)")
ANY_IMPORT = re.compile(r"\bimport\s+(?:type\s+)?(?:Stripe\b|\{[^}]*\bStripe\b[^}]*\}|\*\s+as\s+Stripe\b)[^;]*?from\s*['\"]stripe['\"]|\brequire\s*\(\s*['\"]stripe['\"]\s*\)")
# `import type { Stripe } from "@acme/billing"`: a package that re-exports the Stripe namespace. Only for reading types.
TYPES_IMPORT = re.compile(r"\bimport\s+(?:type\s+)?(?:Stripe\b|\{[^}]*\bStripe\b[^}]*\})[^;]*?from\s*['\"]")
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

    def __init__(self, files: list[str], packages: dict[str, tuple[str, dict]] | None = None):
        self.packages = packages or {}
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
        if not spec.startswith("."):
            found = self._resolve_package(spec)
            if found:
                return found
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


    def _resolve_package(self, spec: str) -> str | None:
        """A workspace package by its package.json name, through its exports / main / src/index."""
        for name in sorted(self.packages, key=len, reverse=True):
            if spec != name and not spec.startswith(name + "/"):
                continue
            directory, entries = self.packages[name]
            sub = "." + spec[len(name):]
            candidates = [entries[sub]] if sub in entries else []
            if sub == ".":
                candidates += ["src/index", "index"]
            else:
                candidates += [sub[2:], "src/" + sub[2:]]
            for candidate in candidates:
                key = posixpath.normpath(posixpath.join(directory, re.sub(r"\.(?:d\.)?(?:m|c)?[jt]sx?$", "", candidate)))
                key = key.replace("/dist/", "/src/") if key not in self.modules and "/dist/" in key else key
                found = self.modules.get(key) or (self.modules.get(key[: -len("/index")]) if key.endswith("/index") else None)
                if found:
                    return found
            return None
        return None


FUNC_DECL = re.compile(rf"\b(?:async\s+)?function\s*\*?\s*({IDENT})\s*(?:<[^>]*>)?\s*\(")
ARROW_DECL = re.compile(rf"\b(?:const|let|var)\s+({IDENT})\s*(?::[^=;\n]+)?=\s*(?:async\s*)?(?:\(|{IDENT}\s*=>)")
METHOD_DECL = re.compile(rf"^[ \t]*(?:(?:public|private|protected|static|async|readonly|override)\s+)*(?:get\s+)?({IDENT})\s*(?:<[^>]*>)?\s*\(", re.M)
NOT_METHODS = {"if", "for", "while", "switch", "catch", "function", "return", "constructor", "super", "await", "typeof", "new", "else", "do", "with"}


def _after_params(source: str, open_paren: int) -> int:
    """Index just past the parameter list that opens at open_paren."""
    params = _scope_tail(source, open_paren + 1)
    return open_paren + 1 + len(params) + 1


def _returns_stripe(source: str, after_params: int, clients: set[str]) -> bool:
    """Does the function whose parameters end at after_params return a Stripe client?

    Yes when its declared return type is Stripe (or Promise<Stripe>), when its body creates one
    with `new Stripe(`, or when it returns a value already known to be a client."""
    head = re.match(r"\s*(?::\s*([^{=;]+?))?\s*(=>|\{)", source[after_params:after_params + 300])
    if not head:
        return False
    if head.group(1) and re.fullmatch(r"(?:Promise\s*<\s*)?Stripe\s*>?(?:\s*\|\s*(?:null|undefined))*", head.group(1).strip()):
        return True
    start = after_params + head.end()
    if head.group(2) == "=>" and not source[start:start + 20].lstrip().startswith("{"):
        body = source[start:start + 400]
        return bool(re.match(r"\s*\(?\s*new\s+Stripe\s*\(", body))
    if head.group(2) == "=>":
        start = source.index("{", start)
    body = _scope_tail(source, start + 1)
    if len(body) > 3000:
        return False
    if re.search(r"\bnew\s+Stripe\s*\(", body):
        return True
    return any(re.search(rf"\breturn\s+(?:await\s+)?{re.escape(c)}\s*[;\n}}]", body) for c in clients)


def local_factories(source: str, clients: set[str]) -> tuple[set[str], set[str]]:
    """(functions, methods) in this file that return a Stripe client."""
    functions, methods = set(), set()
    for pattern in (FUNC_DECL, ARROW_DECL):
        for match in pattern.finditer(source):
            if source[match.end() - 1] == "(":
                after = _after_params(source, match.end() - 1)
            else:  # `x => ...`: a single bare parameter
                after = match.end() - 2
            if _returns_stripe(source, after, clients):
                functions.add(match.group(1))
    if re.search(r"\bclass\b", source):
        for match in METHOD_DECL.finditer(source):
            if match.group(1) in NOT_METHODS:
                continue
            paren = source.find("(", match.start(1))
            if _returns_stripe(source, _after_params(source, paren), clients | {f"this.{c}" for c in clients}):
                methods.add(match.group(1))
    return functions, methods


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
        if ANY_IMPORT.search(source):
            known = {m.group(1) for m in NEW_BINDING.finditer(source)} | {m.group(1) for m in NEW_ASSIGN.finditer(source)}
            exported_list = {exported: local for match in EXPORT_LIST.finditer(source) for local, exported in _pairs(match.group(1))}
            for name in local_factories(source, known)[0]:
                if re.search(rf"\bexport\s+(?:default\s+)?(?:async\s+)?(?:function\s*\*?\s*|(?:const|let|var)\s+){re.escape(name)}\b", source):
                    found.setdefault(name, "factory")
                for exported, local in exported_list.items():
                    if local == name:
                        found.setdefault(exported, "factory")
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
        if ANY_IMPORT.search(source) or factories or clients:
            # Factories and methods defined here: function getStripe(): Stripe {...}, private getStripe() {...}
            functions, methods = local_factories(source, {c for c in clients if not c.startswith("this.")} | {c[5:] for c in clients if c.startswith("this.")})
            factories |= functions
            factories |= {f"this.{m}" for m in methods}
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
                if chain.startswith("webhooks."):
                    continue  # constructEvent and friends verify a signature locally; they call no endpoint
                line = source.count("\n", 0, match.start()) + 1
                method, path = BUILTIN.get(chain, (None, None))
                fields, use, reason = result_use(source, match.start(), match.end())
                found.setdefault((line, chain), {
                    "file": relative, "line": line, "kind": "sdk_endpoint_call", "provider": provider,
                    "package": "stripe", "sdk_call": chain, "host": "api.stripe.com",
                    "path": path, "method": method, "api_version": None,
                    "confidence": confidence, "response_fields": fields, "result_use": use,
                    **({"result_use_reason": reason} if reason else {}),
                })
        calls = [found[key] for key in sorted(found)]
        types = ANY_IMPORT.search(source) or TYPES_IMPORT.search(source)
        if types:
            seen = {ref["line"] for ref in calls}
            calls.extend(ref for ref in typed_reads(source, relative, provider) if ref["line"] not in seen)
        if types or clients or factories:
            seen = {ref["line"] for ref in calls}
            calls.extend(ref for ref in untyped_payload_reads(source, relative, provider) if ref["line"] not in seen)
        return calls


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


def result_use(source: str, call_start: int, call_end: int) -> tuple[list[str], str, str | None]:
    """How the call's result is used, read conservatively.

    "fields_read": the result is discarded (the call is a statement of its own), or it is
    bound to a name (or destructured) and, until the enclosing block ends, only read through
    plain property access or checked for existence (``!x``, ``if (x)``, ``x == null``,
    ``typeof x``, ``x && ...``); response_fields lists every field read.
    "unknown": anything else (not bound, returned, passed on, spread, reassigned, scope too
    long), with a short reason.
    """
    prefix = source[max(0, call_start - 200):call_start]
    # Allow the client expression itself (e.g. "this.stripe" or "getStripe()") between binding and call.
    head = re.sub(r"(?:" + IDENT + r"(?:\s*\([^()]*\))?\s*\.\s*)*$", "", prefix)
    args = _scope_tail(source, call_end)  # the call's own arguments, up to its closing paren
    if len(args) >= MAX_RESULT_SCOPE:
        return [], "unknown", "scope_too_long"
    after_call = call_end + len(args) + 1
    binding = BINDING.search(head)
    if not binding:
        if DISCARD_HEAD.search(head) and DISCARD_TAIL.match(source, after_call):
            return [], "fields_read", "discarded"  # `await stripe.x.update(...);`: nothing reads the result
        return [], "unknown", "not_bound"
    tail = _scope_tail(source, after_call)
    if len(tail) >= MAX_RESULT_SCOPE:
        return [], "unknown", "scope_too_long"
    if binding.group(2) is not None:
        names = []
        for part in binding.group(2).split(","):
            part = part.strip()
            if not part:
                continue
            key = part.split(":", 1)[0].split("=", 1)[0].strip()
            if key.startswith("...") or not re.fullmatch(IDENT, key):
                return [], "unknown", "spread"
            names.append(key)
        return sorted(set(names)), "fields_read", None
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
        if _existence_check(tail[max(0, use.start() - 40):use.start()], after):
            continue
        if re.match(r"\s*=(?![=>])", after):
            return [], "unknown", "reassigned"
        return [], "unknown", "passed_on"
    return sorted(fields), "fields_read", None


# A call that is a statement of its own: preceded by the start of a statement, followed by its end.
DISCARD_HEAD = re.compile(r"(?:^|[;{}]|\)|\belse|\btry|=>\s*\{)\s*(?:await\s+)?$")
DISCARD_TAIL = re.compile(r"[ \t]*(?:;|\}|\r?\n(?!\s*(?:[.?\[(`+\-*/%,&|^<>=:]|in\b|instanceof\b|as\b)))")


def _existence_check(before: str, after: str) -> bool:
    """True when this use of the result only tests whether it exists; nothing is read or passed on."""
    if re.search(r"(?<![!=])!\s*$", before) or re.search(r"\btypeof\s+$", before):
        return True
    if re.match(r"\s*[!=]==?\s*(?:null|undefined)\b", after):
        return True
    if re.match(r"\s*&&", after) or re.match(r"\s*\?(?![.?])", after):
        return True  # `x && …` and `x ? … : …` hand on x only when it is falsy
    if re.search(r"\b(?:if|while)\s*\(\s*$", before) and re.match(r"\s*\)", after):
        return True
    return False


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
    parent (``customers.createTaxId``) or renames (``invoices.retrieveUpcoming``) come from
    SDK_METHODS, and only when this spec has the endpoint.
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
    if operations:
        paths = {(verb.upper(), _shape(path)): path for path, item in spec.get("paths", {}).items() if isinstance(item, dict) for verb in item}
        for chain, (verb, path) in SDK_METHODS.items():
            if (verb, _shape(path)) in paths:
                operations[chain] = (verb, paths[verb, _shape(path)])
    return operations


def _shape(path: str) -> str:
    return re.sub(r"\{[^/{}]+\}", "{}", path)


TYPED_CAST = re.compile(rf"\b(?:const|let|var)\s+({IDENT})\s*(?::[^=;\n]+)?=[^;\n]*?\bas\s+Stripe\.([A-Z]\w*(?:\.[A-Z]\w*)*)(?![\w$.<\[])")
TYPED_ANNOTATION = re.compile(rf"(?<![\w$.])({IDENT})\s*\??\s*:\s*Stripe\.([A-Z]\w*(?:\.[A-Z]\w*)*)(\[\])?(?![\w$.<\[])")
ELEMENT_CALLBACK = r"\s*\??\.\s*(?:filter|map|forEach|find|findLast|some|every|flatMap|sort)\s*\(\s*(?:async\s*)?\(?\s*({ident})\b"


PAYLOAD = r"\.\s*data\s*\??\.\s*object\b"
UNTYPED_PAYLOAD = re.compile(rf"\b(?:const|let|var)\s+(?:({IDENT})|\{{([^{{}}]*)\}})\s*=\s*({IDENT}(?:\s*\.\s*{IDENT})*?)\s*\??{PAYLOAD}\s*(?:!\s*)?(?=;|\n|$)")
DIRECT_READ = re.compile(rf"(?<![\w$.])({IDENT}(?:\s*\.\s*{IDENT})*?)\s*\??{PAYLOAD}(?:\s*as\s+Stripe\.([A-Z]\w*(?:\.[A-Z]\w*)*)\s*\))?\s*!?\s*\??\.\s*({IDENT})")
EVENT_NAME = r"['\"]([a-z0-9_]+(?:\.[a-z0-9_]+)+)['\"]"
CASES = re.compile(rf"(?:\bcase\s*{EVENT_NAME}\s*:\s*)+\{{?")
TYPE_TEST = re.compile(r"\bif\s*\(([^{};]*?\.type\s*===?[^{};]*?)\)\s*\{")
EVENT_PARAM = r"(?<![\w$.]){name}\s*:\s*Stripe\.([A-Z]\w*Event)\b"
CONSTRUCT_EVENT = re.compile(r"\bwebhooks\s*\.\s*constructEvent(?:Async)?\s*\(")
ENDPOINT_CREATE = re.compile(r"\bwebhookEndpoints\s*\.\s*create\s*\(")
ENDPOINT_VERSION = re.compile(r"\bapi_version\s*:\s*['\"]([^'\"]+)['\"]")
PAYLOAD_ARGUMENT = re.compile(rf"(?<![\w$])({IDENT})\s*\(\s*(?:[^()]*?,\s*)?(?:{IDENT}\s*\.\s*)*?{IDENT}\s*{PAYLOAD}")
DECLARED_AS = re.compile(rf"(?:\bfunction\s*\*?\s*({IDENT})|\b(?:const|let|var)\s+({IDENT})\s*=\s*(?:async\s*)?|({IDENT}))\s*\([^()]*$")


def webhook_facts(source: str) -> dict:
    """Where this file verifies webhook events, and API versions it gives to endpoints it creates."""
    line = lambda index: source.count("\n", 0, index) + 1
    versions = []
    for match in ENDPOINT_CREATE.finditer(source):
        found = ENDPOINT_VERSION.search(_scope_tail(source, match.end()))
        if found:
            versions.append({"line": line(match.start()), "version": found.group(1)})
    return {"handlers": [line(m.start()) for m in CONSTRUCT_EVENT.finditer(source)], "endpoint_versions": versions}


def _payload_events(source: str, start: int, event: str) -> list[str]:
    """Event types whose payload is in scope at start: the enclosing `case 'x':` or `if (event.type === 'x')`."""
    best: tuple[int, list[str]] = (-1, [])
    for pattern in (CASES, TYPE_TEST):
        for match in pattern.finditer(source, max(0, start - 8000), start):
            if match.end() <= best[0] or not _still_open(source, match.end(), start):
                continue
            if pattern is TYPE_TEST and re.search(r"!==?|&&\s*!", match.group(1)):
                continue
            names = re.findall(EVENT_NAME, match.group(0))
            best = (match.end(), names)
    if best[1]:
        return best[1]
    typed = re.findall(EVENT_PARAM.format(name=re.escape(event)), source[:start])
    return typed[-1:]


def _still_open(source: str, start: int, end: int) -> bool:
    """Is the block (or switch case) that begins at start still the one enclosing end?"""
    depth, quote, escaped = 0, None, False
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
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
        elif depth == 0 and source.startswith("default", index) and re.match(r"default\s*:", source[index:index + 12]) and not re.match(r"[\w$.]", source[index - 1]):
            return False
    return True


def untyped_payload_reads(source: str, relative: str, provider: str | None) -> list[dict]:
    """Reads on `const invoice = event.data.object` or straight off event.data.object, where TypeScript narrows the type from the event name."""
    found = []

    def add(start: int, fields: set[str], **kind) -> None:
        found.append({
            "file": relative, "line": source.count("\n", 0, start) + 1, "kind": "sdk_typed_value", "provider": provider, "package": "stripe",
            **kind, "origin": "webhook", "host": "api.stripe.com", "confidence": "event_type_field_read",
            "response_fields": sorted(fields), "result_use": "fields_read",
        })

    for match in DIRECT_READ.finditer(source):  # event.data.object.customer, (event.data.object as Stripe.Invoice).customer
        if match.group(2):
            add(match.start(), {match.group(3)}, sdk_type=match.group(2))
        elif events := _payload_events(source, match.start(), re.sub(r"\s+", "", match.group(1)).rsplit(".", 1)[-1]):
            add(match.start(), {match.group(3)}, webhook_events=sorted(set(events)))
    for match in UNTYPED_PAYLOAD.finditer(source):
        events = _payload_events(source, match.start(), re.sub(r"\s+", "", match.group(3)).rsplit(".", 1)[-1])
        if not events:
            continue
        if match.group(2) is not None:
            keys = [part.split(":", 1)[0].split("=", 1)[0].strip() for part in match.group(2).split(",")]
            fields = {k for k in keys if re.fullmatch(IDENT, k)}
        else:
            fields = _plain_reads(match.group(1), _scope_tail(source, match.end()))
        if fields:
            add(match.start(), fields, webhook_events=sorted(set(events)))
    return found


def payload_callees(source: str) -> set[str]:
    """Functions handed a webhook payload: `handlePaid(event.data.object as Stripe.Invoice)`, or a variable bound to one."""
    names = {m.group(1) for m in PAYLOAD_ARGUMENT.finditer(source)}
    bound = {m.group(1) for m in re.finditer(rf"\b(?:const|let|var)\s+({IDENT})\s*(?::[^=;\n]+)?=\s*[^;\n]*?{PAYLOAD}", source)}
    for name in bound:
        names |= {m.group(1) for m in re.finditer(rf"(?<![\w$])({IDENT})\s*\((?:[^()]*?,)?\s*{re.escape(name)}\s*[,)]", source)}
    return names - NOT_METHODS


def typed_reads(source: str, relative: str, provider: str | None) -> list[dict]:
    """Field reads on values typed as a Stripe object (``x as Stripe.Invoice``, ``(sub: Stripe.Subscription)``).

    This is how webhook payloads (``event.data.object as Stripe.Invoice``) and objects handed between
    functions are read. Only plain property reads are recorded; a typed value that is passed on is not
    flagged, because the reads are what tie the code to a field.
    """
    found: dict[tuple[int, str], dict] = {}
    for pattern in (TYPED_CAST, TYPED_ANNOTATION):
        for match in pattern.finditer(source):
            name, type_name = match.group(1), match.group(2)
            if name in {"const", "let", "var", "return", "type", "as"}:
                continue
            statement = re.match(r"[^;\n]*", source[match.end():])
            line_start = source.rfind("\n", 0, match.start()) + 1
            declared = re.match(r"\s*(?:export\s+)?(?:const|let|var)\b", source[line_start:match.start() + 1]) or pattern is TYPED_CAST
            if declared:
                body = match.end() + (statement.end() if statement else 0)
            else:
                # A parameter: reads happen in the function body that follows the parameter list.
                brace = source.find("{", match.end(), match.end() + 400)
                if brace < 0:
                    continue
                body = brace + 1
            tail = _scope_tail(source, body)
            if pattern is TYPED_ANNOTATION and match.group(3):
                # An array of Stripe objects: follow element callbacks (subs.filter((s) => s.x)) and for-of loops.
                fields = set()
                element = rf"(?<![\w$.]){re.escape(name)}" + ELEMENT_CALLBACK.format(ident=IDENT)
                for each in re.finditer(element, tail):
                    args = tail.index("(", each.start()) + 1  # the whole callback, not just its parameter list
                    fields |= _plain_reads(each.group(1), _scope_tail(tail, args))
                for each in re.finditer(rf"\bfor\s*\(\s*(?:const|let|var)\s+({IDENT})\s+of\s+{re.escape(name)}\s*\)", tail):
                    brace = tail.find("{", each.end(), each.end() + 20)
                    loop = _scope_tail(tail, brace + 1) if brace >= 0 else tail[each.end():each.end() + 400].split(";", 1)[0]
                    fields |= _plain_reads(each.group(1), loop)
            else:
                fields = _plain_reads(name, tail)
            if not fields:
                continue
            origin, declared_in = {}, None if declared else DECLARED_AS.search(source, max(0, match.start() - 400), match.start())
            if declared and re.search(PAYLOAD, source[match.start():match.end() + (statement.end() if statement else 0)]):
                origin = {"origin": "webhook"}
            elif declared_in:
                origin = {"parameter_of": next(g for g in declared_in.groups() if g)}
            line = source.count("\n", 0, match.start()) + 1
            entry = found.setdefault((line, type_name), {
                "file": relative, "line": line, "kind": "sdk_typed_value", "provider": provider, "package": "stripe",
                "sdk_type": type_name, "host": "api.stripe.com", "confidence": "type_annotation_field_read",
                "response_fields": [], "result_use": "fields_read", **origin,
            })
            entry["response_fields"] = sorted(set(entry["response_fields"]) | fields)
    return [found[key] for key in sorted(found)]


def _plain_reads(name: str, text: str) -> set[str]:
    """Fields read as name.field, name?.field or name["field"] in text."""
    fields = {m.group(1) for m in re.finditer(rf"(?<![\w$.]){re.escape(name)}\s*\??\.\s*({IDENT})", text)}
    fields |= {m.group(1) for m in re.finditer(rf"(?<![\w$.]){re.escape(name)}\s*\??\.?\[\s*['\"]([^'\"]+)['\"]\s*\]", text)}
    return fields


def sdk_types(spec: dict) -> dict[str, str]:
    """Map stripe-node type names (``Invoice``, ``Checkout.Session``) to component schema names."""
    types: dict[str, str] = {}
    schemas = spec.get("components", {}).get("schemas", {}) if isinstance(spec.get("components"), dict) else {}
    for key, schema in schemas.items() if isinstance(schemas, dict) else []:
        resource = schema.get("x-stripeResource") if isinstance(schema, dict) else None
        if not isinstance(resource, dict) or not isinstance(resource.get("class_name"), str):
            continue
        package = str(resource.get("in_package") or "")
        types.setdefault(f"{package}.{resource['class_name']}" if package else resource["class_name"], key)
    return types


def sdk_events(spec: dict) -> dict[str, str]:
    """Map webhook event names (``invoice.paid``, and the SDK's ``InvoicePaidEvent``) to the schema of data.object."""
    events: dict[str, str] = {}
    schemas = spec.get("components", {}).get("schemas", {}) if isinstance(spec.get("components"), dict) else {}
    for schema in schemas.values() if isinstance(schemas, dict) else []:
        event = schema.get("x-stripeEvent") if isinstance(schema, dict) else None
        name = event.get("type") if isinstance(event, dict) else None
        ref = ((schema.get("properties") or {}).get("object") or {}).get("$ref") if isinstance(name, str) else None
        if isinstance(ref, str):
            key = ref.rsplit("/", 1)[-1]
            events[name] = key
            events["".join(p[:1].upper() + p[1:] for p in re.split(r"[._]", name)) + "Event"] = key
    return events
