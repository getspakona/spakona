"""One-command Stripe setup: find the API version this repository runs, and save the matching baseline.

Nothing here guesses. The version comes from the code (`apiVersion` in `new Stripe(...)`) or from the
installed SDK's built-in default, with the file it was read from. When the repository gives no answer, or
more than one, setup stops and asks for --api-version: a baseline from the wrong version reports changes
the code never went through.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .core import (EXCLUDED, MAX_PROVIDER_BYTES, MAX_SOURCE_BYTES, SOURCE_SUFFIXES, SpakonaError, _read_bounded, _without_comments,
                   baseline_path, load_providers, load_spec, providers_dir, resolve_spec, save_baseline)
from .fetch import FetchError, _download, validate_url
from .stripe_data import API_VERSIONS, LAST_SDK
from .stripe_sdk import IDENT, VALUE_IMPORT, _scope_tail

SPEC_URL = "https://raw.githubusercontent.com/stripe/openapi/{ref}/openapi/spec3.sdk.json"
SDK_TAG_URL = "https://raw.githubusercontent.com/stripe/stripe-node/v{version}/OPENAPI_VERSION"
PROVIDER = {"schema_version": 1, "id": "stripe", "name": "Stripe", "api_hosts": ["api.stripe.com"], "sdk_packages": ["stripe"],
            "contract_source": "https://github.com/stripe/openapi", "latest_spec_url": SPEC_URL.format(ref="master")}
MAX_LOCKFILE_BYTES = 64 * 1024 * 1024
LOCKFILES = ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock")
NEW_STRIPE = re.compile(r"\bnew\s+Stripe\s*\(")
API_VERSION = re.compile(rf"\bapiVersion\s*:\s*(?:(['\"`])([^'\"`]+)\1|({IDENT}(?:\s*\.\s*{IDENT})*))")
SHORTHAND = re.compile(r"[{,]\s*apiVersion\s*[,}]")
# Clients in tests and examples say little about production; they count only when there is nothing else.
SIDE_PATH = re.compile(r"(?:^|/)(?:tests?|__tests__|__mocks__|e2e|examples?|fixtures|mocks?)/|\.(?:test|spec)\.\w+$")
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _semver(text: str) -> tuple[int, int, int] | None:
    match = SEMVER.match(text)
    return tuple(int(p) for p in match.groups()) if match else None


def clean_version(value: str) -> str:
    """'2022-11-15; beta=v3' -> '2022-11-15'."""
    return value.split(";", 1)[0].strip()


def spec_url(api_version: str) -> str | None:
    """The pinned spec URL for a Stripe API version. '2025-03-31' finds '2025-03-31.basil'."""
    wanted = clean_version(api_version)
    for version, tag, _ in API_VERSIONS:
        if wanted == version or wanted == version.split(".", 1)[0]:
            return SPEC_URL.format(ref=tag)
    return None


def _full_name(api_version: str) -> str:
    wanted = clean_version(api_version)
    return next((v for v, _, _ in API_VERSIONS if wanted in (v, v.split(".", 1)[0])), wanted)


def require_spec_url(api_version: str) -> str:
    url = spec_url(api_version)
    if not url:
        raise SpakonaError("unknown_api_version", f"No published Stripe spec is known for API version '{clean_version(api_version)}' (known: {API_VERSIONS[0][0]} to {API_VERSIONS[-1][0]}; "
                           "previews aren't covered). Save the baseline by hand: spakona baseline --name stripe --provider stripe --spec <spec URL>")
    return url


def _walk(root: Path):
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED and not (Path(directory) / d).is_symlink())
        for name in sorted(files):
            path = Path(directory) / name
            if not path.is_symlink():
                yield path


def _pinned(source: str, args: str, constants: dict[str, set[str]]) -> tuple[str | None, bool]:
    """(literal apiVersion or None, resolved?) for one `new Stripe(...)` call's arguments."""
    found = API_VERSION.search(args)
    if not found and SHORTHAND.search(args):
        name = "apiVersion"
    elif not found:
        # `new Stripe(key, options)`: options built elsewhere may set a version we can't see here.
        depth, parts = 0, [""]
        for char in args:
            depth += (char in "([{") - (char in ")]}")
            if char == "," and depth == 0:
                parts.append("")
            else:
                parts[-1] += char
        options = parts[1].strip() if len(parts) > 1 else ""
        if not options or (options.startswith("{") and "..." not in options):
            return None, True
        elsewhere = {m.group(2) for m in API_VERSION.finditer(source) if m.group(2)}
        return (elsewhere.pop(), True) if len(elsewhere) == 1 else (None, False)
    elif found.group(2):
        return found.group(2), "${" not in found.group(2)
    else:
        name = re.sub(r"\s+", "", found.group(3)).rsplit(".", 1)[-1]
        if name in {"null", "undefined"}:
            return None, True
    values = constants.get(name, set())
    return (next(iter(values)), True) if len(values) == 1 else (None, False)


CONSTANT = re.compile(rf"\b({IDENT})\s*(?::[^=;\n{{]+)?\s*[=:]\s*(['\"`])(\d{{4}}-\d{{2}}-\d{{2}}(?:\.[a-z]+)?[^'\"`]*)\2")


def _clients(root: Path) -> tuple[list[dict], list[Path]]:
    """Every `new Stripe(...)` with the version it pins, and every package.json that depends on stripe."""
    sources, manifests, constants = [], [], {}
    for path in _walk(root):
        try:
            if path.name == "package.json":
                data = json.loads(_read_bounded(path, MAX_PROVIDER_BYTES * 16))
                if isinstance(data, dict) and _declared(data):
                    manifests.append(path)
                continue
            if path.suffix not in SOURCE_SUFFIXES or path.name.endswith(".d.ts"):
                continue
            text = _read_bounded(path, MAX_SOURCE_BYTES).decode("utf-8")
        except (SpakonaError, ValueError):
            continue
        has_client = "Stripe" in text and NEW_STRIPE.search(text)
        if not has_client and not CONSTANT.search(text):
            continue
        clean = _without_comments(text)
        for match in CONSTANT.finditer(clean):
            constants.setdefault(match.group(1), set()).add(match.group(3))
        if has_client and VALUE_IMPORT.search(clean):
            sources.append((path, clean))
    clients = []
    for path, clean in sources:
        local: dict[str, set[str]] = {}
        for match in CONSTANT.finditer(clean):
            local.setdefault(match.group(1), set()).add(match.group(3))
        for match in NEW_STRIPE.finditer(clean):
            version, resolved = _pinned(clean, _scope_tail(clean, match.end()), {**constants, **local})
            clients.append({"file": path.relative_to(root).as_posix(), "line": clean.count("\n", 0, match.start()) + 1,
                            "api_version": clean_version(version) if version else None, "resolved": resolved})
    main = [c for c in clients if not SIDE_PATH.search(c["file"])]
    return main or clients, manifests


def _declared(manifest: dict) -> str | None:
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        section = manifest.get(key)
        if isinstance(section, dict) and isinstance(section.get("stripe"), str):
            return section["stripe"]
    return None


def _locked(root: Path, directory: Path, declared: str) -> tuple[str, str] | None:
    """(version, lockfile) of the stripe package that `directory`'s package.json resolves to."""
    for folder in [directory, *directory.parents]:
        if not folder.is_relative_to(root):
            break
        for name in LOCKFILES:
            path = folder / name
            if not path.is_file() or path.is_symlink():
                continue
            try:
                text = _read_bounded(path, MAX_LOCKFILE_BYTES).decode("utf-8", errors="replace")
            except SpakonaError:
                continue
            version = _from_lockfile(name, text, directory.relative_to(folder).as_posix(), declared)
            if version and _semver(version):
                return SEMVER.match(version).group(0), path.relative_to(root).as_posix()
    return None


def _from_lockfile(name: str, text: str, workspace: str, declared: str) -> str | None:
    if name in {"package-lock.json", "npm-shrinkwrap.json"}:
        try:
            data = json.loads(text)
        except ValueError:
            return None
        packages = data.get("packages") if isinstance(data, dict) else None
        if isinstance(packages, dict):
            here = "" if workspace == "." else workspace + "/"
            for key in (f"{here}node_modules/stripe", "node_modules/stripe"):
                if isinstance(packages.get(key), dict) and isinstance(packages[key].get("version"), str):
                    return packages[key]["version"]
        entry = ((data.get("dependencies") or {}) if isinstance(data, dict) else {}).get("stripe")
        return entry.get("version") if isinstance(entry, dict) else None
    if name == "pnpm-lock.yaml":
        # Read line by line: a YAML parse of a large pnpm lockfile takes tens of seconds.
        importers = re.search(r"^importers:\n(.*?)(?=^\S)", text + "\nend:\n", re.M | re.S)
        block = text
        if importers:
            section = re.search(rf"^  ['\"]?{re.escape(workspace)}['\"]?:\n(.*?)(?=^  \S|\Z)", importers.group(1), re.M | re.S)
            if not section:
                return None
            block = section.group(1)
        found = re.search(r"^\s+stripe:\s*\n(?:\s+specifier:.*\n)?\s+version:\s*['\"]?(\d[^\s('\"]*)", block, re.M) or re.search(r"^\s+stripe:\s*['\"]?(\d+\.\d+\.\d+)", block, re.M)
        return found.group(1) if found else None
    if name == "yarn.lock":
        found_all = []
        for match in re.finditer(r"^(\"?stripe@[^\n]*):\n((?:[ \t]+[^\n]*\n?)+)", text, re.M):
            version = re.search(r"^\s+version:?\s+\"?([^\"\s]+)", match.group(2), re.M)
            if version:
                ranges = {part.strip().strip('"').removeprefix("stripe@").removeprefix("npm:") for part in match.group(1).split(",")}
                if declared in ranges:
                    return version.group(1)
                found_all.append(version.group(1))
        return found_all[0] if len(set(found_all)) == 1 else None
    versions = set(re.findall(r"\"stripe\":\s*\[\s*\"stripe@(\d+\.\d+\.\d+)", text))  # bun.lock
    return versions.pop() if len(versions) == 1 else None


def _installed(root: Path, manifest: Path) -> dict | None:
    """The stripe version one package.json gives: from its lockfile, else the lowest version its range allows."""
    declared = _declared(json.loads(_read_bounded(manifest, MAX_PROVIDER_BYTES * 16)))
    locked = _locked(root, manifest.parent, declared)
    if locked:
        return {"sdk": locked[0], "source": locked[1]}
    found = re.fullmatch(r"[\^~]?v?(\d+\.\d+\.\d+)", declared.strip())
    if found:
        return {"sdk": found.group(1), "source": manifest.relative_to(root).as_posix(), "from_range": not declared.strip()[0].isdigit()}
    return None


def _sdk_default(sdk: str, offline: bool) -> dict:
    """The API version a stripe-node release uses when the code sets none, as {'api_version'} or a spec {'tag'}."""
    number = _semver(sdk)
    if number < (12, 0, 0):
        raise SpakonaError("account_default_version", f"stripe {sdk} uses your Stripe account's default API version when the code sets no apiVersion. "
                           "Find it in the Stripe Dashboard (Workbench), then rerun with --api-version")
    if number <= _semver(LAST_SDK):
        return {"api_version": [v for v, _, first in API_VERSIONS if _semver(first) <= number][-1]}
    if offline:
        raise SpakonaError("unknown_api_version", f"stripe {sdk} is newer than this spakona knows, and --offline can't look it up; pass --api-version")
    url = SDK_TAG_URL.format(version=sdk)
    try:
        tag = _download(validate_url(url), {}, 100)[1].decode("ascii", errors="replace").strip()
    except FetchError as exc:
        raise SpakonaError(exc.code, f"stripe {sdk} is newer than this spakona knows, and its spec version couldn't be looked up ({exc}); pass --api-version") from exc
    if not re.fullmatch(r"v\d+", tag):
        raise SpakonaError("unknown_api_version", f"stripe {sdk} doesn't say which spec it was built from; pass --api-version")
    return {"tag": tag}


def detect_version(root: Path, *, offline: bool = False) -> dict:
    """{'api_version' | 'tag', 'evidence': [str], 'warnings': [str]}, or an error that says what to pass."""
    root = root.resolve(strict=True)
    clients, manifests = _clients(root)
    if not clients and not manifests:
        raise SpakonaError("stripe_not_found", "No `new Stripe(...)` in TypeScript files and no package.json that depends on stripe. Pass --repo, or --api-version to set up anyway")
    unresolved = [c for c in clients if not c["resolved"]]
    if unresolved:
        raise SpakonaError("api_version_not_literal", "Can't read the apiVersion passed at " + ", ".join(f"{c['file']}:{c['line']}" for c in unresolved[:5]) + "; rerun with --api-version")
    found: dict[str, dict] = {}
    warnings: list[str] = []

    def add(where: str, manifest: Path) -> None:
        installed = _installed(root, manifest)
        if not installed:
            raise SpakonaError("sdk_version_unknown", f"{where} sets no apiVersion, and the stripe version in {manifest.relative_to(root).as_posix()} can't be read; rerun with --api-version")
        default = _sdk_default(installed["sdk"], offline)
        entry = found.setdefault(default.get("api_version") or default["tag"], {**default, "evidence": []})
        entry["evidence"].append(f"{where}: no apiVersion, so the default of stripe {installed['sdk']} ({installed['source']})")
        if installed.get("from_range"):
            warnings.append(f"No lockfile found: assumed stripe {installed['sdk']}, the lowest version {installed['source']} allows")

    for client in clients:
        where = f"{client['file']}:{client['line']}"
        if client["api_version"]:
            version = _full_name(client["api_version"])
            found.setdefault(version, {"api_version": version, "evidence": []})["evidence"].append(f"{where}: apiVersion '{client['api_version']}'")
            continue
        folder = (root / client["file"]).parent
        near = next((m for d in [folder, *folder.parents] for m in manifests if m.parent == d), None)
        if near is None:
            if len(manifests) != 1:
                raise SpakonaError("sdk_version_unknown", f"{where} sets no apiVersion, and no single package.json says which stripe version it uses; rerun with --api-version")
            near = manifests[0]
        add(where, near)
    if not clients:
        warnings.append("No `new Stripe(...)` found in TypeScript files, so this assumes the SDK's default API version")
        for manifest in manifests:
            add(manifest.relative_to(root).as_posix(), manifest)
    if len(found) > 1:
        lines = "; ".join(f"{version} ({entry['evidence'][0]})" for version, entry in sorted(found.items()))
        raise SpakonaError("several_api_versions", f"This repository runs more than one Stripe API version: {lines}. Pick one with --api-version, or run once per service with --repo")
    entry = next(iter(found.values()))
    entry["evidence"] = entry["evidence"][:5]
    return {**entry, "warnings": sorted(set(warnings))}


def webhook_record(root: Path, version: str, *, offline: bool = False) -> dict:
    """What a baseline stores about the webhook endpoint's API version: enough to pull the same spec again."""
    url = require_spec_url(version)
    local, _ = resolve_spec(root, url, offline=offline)
    spec, digest = load_spec(local)
    return {"version": (spec.get("info") or {}).get("version"), "source_kind": "url", "source": url, "source_sha256": digest}


def setup_stripe(root: Path, *, api_version: str | None = None, webhook_version: str | None = None, name: str = "stripe", force: bool = False, offline: bool = False) -> dict:
    """Write the Stripe provider definition and a baseline for the API version this repository runs."""
    root = root.resolve(strict=True)
    if baseline_path(root, name).exists() and not force:
        raise SpakonaError("baseline_exists", f"Stripe is already set up (baseline '{name}'). Run: spakona check --name {name}. To set it up again after an upgrade, pass --force; the old baseline is archived")
    if api_version:
        detected = {"api_version": _full_name(api_version), "evidence": ["--api-version"], "warnings": []}
    else:
        detected = detect_version(root, offline=offline)
    url = require_spec_url(detected["api_version"]) if "api_version" in detected else SPEC_URL.format(ref=detected["tag"])
    local, _ = resolve_spec(root, url, offline=offline)
    spec, _ = load_spec(local)
    actual = (spec.get("info") or {}).get("version")
    if "api_version" in detected and actual != detected["api_version"]:
        raise SpakonaError("version_mismatch", f"The spec at {url} is for {actual}, not {detected['api_version']}")
    extra = {"webhook": webhook_record(root, webhook_version, offline=offline)} if webhook_version else None
    existing = next((p for p in load_providers(root) if "stripe" in p["sdk_packages"]), None)
    if existing and not existing.get("latest_spec_url"):
        raise SpakonaError("invalid_provider", f"{existing['definition']} has no latest_spec_url; add {PROVIDER['latest_spec_url']}")
    target = providers_dir(root) / "stripe.json"
    if not existing:
        if target.exists():
            raise SpakonaError("provider_exists", f"{target.relative_to(root)} exists but doesn't list the stripe package; add it to sdk_packages")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(PROVIDER, indent=2) + "\n")
    try:
        load_providers(root)
        saved = save_baseline(root, name, url, provider=existing["id"] if existing else "stripe", replace=force, offline=True, extra=extra)
    except SpakonaError:
        if not existing:
            target.unlink(missing_ok=True)
        raise
    return {"status": "stripe_ready", "api_version": actual, "evidence": detected["evidence"], "warnings": detected["warnings"],
            "webhook_version": extra["webhook"]["version"] if extra else None, "provider": existing["definition"] if existing else str(target.relative_to(root)),
            "baseline": Path(saved["path"]).relative_to(root).as_posix(), "baseline_name": name, "spec": url,
            "next_steps": [f"spakona check --name {name} --fail-on-match", "Commit .spakona/providers/ and .spakona/baselines/; ignore .spakona/cache/"]}
