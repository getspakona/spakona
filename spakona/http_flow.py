"""Which response fields code reads from a literal fetch() or axios call.

Read conservatively, the same way as Stripe SDK results (stripe_sdk.result_use):

- fetch: ``const res = await fetch(url)`` then ``const data = await res.json()`` (or
  ``const data = await (await fetch(url)).json()``), then plain property reads or
  destructuring of ``data``. ``res.ok``, ``res.status``, ``res.headers`` and similar
  metadata reads are allowed.
- axios: ``const { data } = await axios.get(url)`` then reads of ``data``, or
  ``const res = await axios.get(url)`` then ``res.data.field`` reads.

"fields_read" means every use of the body was a plain field read, so response_fields
lists all of them. Anything else is "unknown", with a short reason, and the call is
then treated as possibly reading any field.
"""

from __future__ import annotations

import re

from .stripe_sdk import BINDING, IDENT, MAX_RESULT_SCOPE, _scope_tail

RESPONSE_META = {"ok", "status", "statusText", "headers", "url", "redirected", "type", "bodyUsed"}
AXIOS_META = {"status", "statusText", "headers", "config", "request"}

# Why field use couldn't be determined; shown in the report.
REASONS = {
    "not_bound": "result isn't assigned to a variable",
    "response_passed_on": "response object is passed on or returned",
    "body_not_json": "body isn't read with .json()",
    "body_passed_on": "parsed body is passed on, returned or spread",
    "scope_too_long": "function too long to follow",
    "promise_chain": ".then() chains aren't followed",
}


def _uses(tail: str, name: str) -> list[re.Match]:
    found = []
    for use in re.finditer(rf"(?<![\w$]){re.escape(name)}(?![\w$])", tail):
        before = tail[max(0, use.start() - 3):use.start()]
        if before.endswith(".") and not before.endswith("..."):
            continue  # someone else's property with the same name, e.g. other.data
        if re.match(r"\s*:(?!:)", tail[use.end():use.end() + 3]) and re.search(r"[{,]\s*$", tail[max(0, use.start() - 40):use.start()]):
            continue  # an object key, e.g. { data: 1 }
        found.append(use)
    return found


def _access(after: str) -> str | None:
    """The field name if the text right after a variable is a plain property access."""
    access = re.match(r"\s*\??\.\s*(" + IDENT + r")", after)
    if access:
        return access.group(1)
    bracket = re.match(r"\s*\??\.?\[\s*['\"]([^'\"]+)['\"]\s*\]", after)
    return bracket.group(1) if bracket else None


def _destructured(names: str) -> list[str] | None:
    keys = []
    for part in names.split(","):
        part = part.strip()
        if not part:
            continue
        key = part.split(":", 1)[0].split("=", 1)[0].strip()
        if key.startswith("...") or not re.fullmatch(IDENT, key):
            return None
        keys.append(key)
    return keys


def body_reads(tail: str, name: str) -> tuple[list[str], bool]:
    """(fields read, every use was a plain field read) for a parsed body bound to name."""
    fields, clean = set(), True
    for use in _uses(tail, name):
        after = tail[use.end():use.end() + 80]
        if re.match(r"\s*=(?!=)", after):
            return sorted(fields), False  # reassigned
        field = _access(after)
        if field:
            fields.add(field)
        else:
            clean = False
    return sorted(fields), clean


def _binding(prefix: str) -> re.Match | None:
    return BINDING.search(prefix[-200:])


def literal_result_use(source: str, kind: str, start: int, call_end: int) -> dict:
    """Field use for a fetch/axios call spanning source[start:call_end] (call_end is past its closing paren).

    Returns {"response_fields": [...], "result_use": "fields_read"|"unknown", "result_use_reason"?: key of REASONS}.
    """
    def unknown(reason: str, fields: list[str] | None = None) -> dict:
        return {"response_fields": sorted(set(fields or [])), "result_use": "unknown", "result_use_reason": reason}

    prefix = source[max(0, start - 200):start]
    if kind == "fetch":
        inline = re.search(r"\(\s*await\s*$", prefix)
        if inline:
            # const data = await (await fetch(url)).json()
            rest = re.compile(r"\s*\)\s*\.\s*json\s*\(\s*\)").match(source, call_end)
            binding = _binding(prefix[:inline.start()])
            if not rest:
                return unknown("body_not_json")
            if not binding:
                return unknown("not_bound")
            tail = _scope_tail(source, rest.end())
            if len(tail) >= MAX_RESULT_SCOPE:
                return unknown("scope_too_long")
            return _body_result(binding, tail)
    tail = _scope_tail(source, call_end)
    if len(tail) >= MAX_RESULT_SCOPE:
        return unknown("scope_too_long")
    if re.match(r"\s*\.\s*then\b", tail):
        return unknown("promise_chain")

    if kind == "fetch":
        binding = _binding(prefix)
        if not binding:
            return unknown("not_bound")
        if binding.group(2) is not None:
            return unknown("response_passed_on")  # destructuring a Response: not a body read
        response = binding.group(1)
        json_end = None
        for use in _uses(tail, response):
            after = tail[use.end():use.end() + 80]
            field = _access(after)
            if field in RESPONSE_META:
                continue
            if field == "json" and json_end is None:
                call = re.match(r"\s*\??\.\s*json\s*\(\s*\)", after)
                body_binding = _binding(tail[:use.start()])
                if call and body_binding:
                    json_end = use.end() + call.end()
                    found = body_binding
                    continue
                return unknown("body_passed_on")
            if field in {"text", "blob", "arrayBuffer", "formData", "body"}:
                return unknown("body_not_json")
            return unknown("response_passed_on")
        if json_end is None:
            return unknown("body_not_json")
        return _body_result(found, tail[json_end:])

    # axios / axios.get / axios.post ...
    binding = _binding(prefix)
    if not binding:
        return unknown("not_bound")
    if binding.group(2) is not None:
        keys = _destructured(binding.group(2))
        if keys is None:
            return unknown("body_passed_on")
        if "data" not in keys:
            return {"response_fields": [], "result_use": "fields_read"}
        local = re.search(r"(?:^|,)\s*data\s*(?::\s*(" + IDENT + r"))?\s*(?:=|,|$)", binding.group(2))
        name = (local.group(1) if local and local.group(1) else "data")
        fields, clean = body_reads(tail, name)
        return {"response_fields": fields, "result_use": "fields_read"} if clean else unknown("body_passed_on", fields)
    response = binding.group(1)
    fields, clean = set(), True
    for use in _uses(tail, response):
        after = tail[use.end():use.end() + 120]
        field = _access(after)
        if field in AXIOS_META:
            continue
        if field != "data":
            return unknown("response_passed_on", list(fields))
        inner = re.match(r"\s*\??\.\s*data", after)
        sub = _access(after[inner.end():]) if inner else None
        if sub:
            fields.add(sub)
        else:
            clean = False
    return {"response_fields": sorted(fields), "result_use": "fields_read"} if clean else unknown("body_passed_on", list(fields))


def _body_result(binding: re.Match, tail: str) -> dict:
    if binding.group(2) is not None:
        keys = _destructured(binding.group(2))
        if keys is None:
            return {"response_fields": [], "result_use": "unknown", "result_use_reason": "body_passed_on"}
        return {"response_fields": sorted(set(keys)), "result_use": "fields_read"}
    fields, clean = body_reads(tail, binding.group(1))
    if clean:
        return {"response_fields": fields, "result_use": "fields_read"}
    return {"response_fields": fields, "result_use": "unknown", "result_use_reason": "body_passed_on"}
