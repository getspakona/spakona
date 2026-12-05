"""Pull a provider's published OpenAPI document over HTTPS into the repository's .spakona cache."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from . import __version__

TIMEOUT_SECONDS = 30
CACHE_DIR = ("cache", "specs")


class FetchError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def validate_url(url: str) -> str:
    """HTTPS only, no embedded credentials, and no private or loopback hosts."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise FetchError("invalid_url", f"Spec URLs must be https:// URLs: {url}")
    if parsed.username or parsed.password:
        raise FetchError("invalid_url", "Spec URLs must not embed credentials")
    host = parsed.hostname
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise FetchError("invalid_url", f"Spec URL points at a non-public address: {host}")
    if literal is None and not _proxied():
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise FetchError("fetch_failed", f"Cannot resolve {host}: {exc}") from exc
        if any(not ipaddress.ip_address(info[4][0]).is_global for info in infos):
            raise FetchError("invalid_url", f"Spec URL resolves to a non-public address: {host}")
    return url


def _proxied() -> bool:
    return any(os.environ.get(key) for key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"))


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(url: str, headers: dict[str, str], limit: int) -> tuple[int, bytes, dict[str, str]]:
    """Return (status, body, response headers); status 304 means the cached copy is current."""
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": f"spakona/{__version__}", "Accept": "application/json, application/yaml, */*", **headers})
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise FetchError("spec_too_large", f"Spec at {url} is larger than {limit} bytes")
            body = response.read(limit + 1)
            if len(body) > limit:
                raise FetchError("spec_too_large", f"Spec at {url} is larger than {limit} bytes")
            return response.status, body, {k.lower(): v for k, v in response.headers.items()}
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, b"", {}
        raise FetchError("fetch_failed", f"{url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise FetchError("fetch_failed", f"Cannot fetch {url}: {getattr(exc, 'reason', exc)}") from exc


def _suffix(url: str) -> str:
    path = urlparse(url).path.lower()
    return ".yaml" if path.endswith((".yaml", ".yml")) else ".json"


def fetch_spec(state_dir: Path, url: str, *, limit: int, offline: bool = False) -> tuple[Path, dict]:
    """Download url into state_dir/cache/specs, revalidating an existing copy with ETag/Last-Modified.

    offline=True uses the cached copy without touching the network.
    """
    validate_url(url)
    cache = state_dir.joinpath(*CACHE_DIR)
    key = hashlib.sha256(url.encode()).hexdigest()[:24]
    body_path = cache / f"{key}{_suffix(url)}"
    meta_path = cache / f"{key}.meta.json"
    meta = {}
    if meta_path.exists() and body_path.exists():
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, json.JSONDecodeError):
            meta = {}
    if offline:
        if not meta:
            raise FetchError("not_cached", f"--offline: no cached copy of {url}; run once without --offline")
        return body_path, {**meta, "from_cache": True}
    headers = {}
    if meta.get("etag"):
        headers["If-None-Match"] = meta["etag"]
    if meta.get("last_modified"):
        headers["If-Modified-Since"] = meta["last_modified"]
    status, body, response_headers = _download(url, headers, limit)
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    if status == 304 and meta:
        meta = {**meta, "checked_at": now}
        _write_atomic(meta_path, json.dumps(meta, indent=2).encode())
        return body_path, {**meta, "from_cache": True}
    cache.mkdir(parents=True, exist_ok=True)
    _write_atomic(body_path, body)
    meta = {"url": url, "fetched_at": now, "checked_at": now, "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
            "etag": response_headers.get("etag"), "last_modified": response_headers.get("last-modified")}
    _write_atomic(meta_path, json.dumps(meta, indent=2).encode())
    return body_path, {**meta, "from_cache": False}


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".fetch-", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
