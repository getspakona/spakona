"""Pulling the latest OpenAPI: provider latest_spec_url, cache revalidation, offline, URL safety."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spakona import fetch
from spakona.core import SpakonaError, check_changes, load_providers, save_baseline

LATEST_URL = "https://specs.example.com/openapi.json"


def spec_bytes(props):
    return json.dumps({"openapi": "3.1.0", "info": {"title": "t", "version": "v-" + "-".join(sorted(props))}, "servers": [{"url": "https://api.example.com"}],
                       "paths": {"/things": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": {p: {"type": "string"} for p in props}}}}}}}}}}).encode()


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        providers = self.root / ".spakona" / "providers"
        providers.mkdir(parents=True)
        (providers / "example.json").write_text(json.dumps({"schema_version": 1, "id": "example", "name": "Example", "api_hosts": ["api.example.com"], "latest_spec_url": LATEST_URL}))
        (self.root / "app.ts").write_text("const r = await fetch('https://api.example.com/things');\n")
        old = self.root / "old.json"
        old.write_bytes(spec_bytes(["id", "name"]))
        save_baseline(self.root, "example", old, provider="example")
        self.calls = []

    def serve(self, body, etag='"v1"'):
        def fake(url, headers, limit):
            self.calls.append((url, dict(headers)))
            if headers.get("If-None-Match") == etag:
                return 304, b"", {}
            return 200, body, {"etag": etag}
        return patch.object(fetch, "_download", side_effect=fake), patch.object(fetch, "validate_url", side_effect=lambda u: u)

    def test_check_pulls_the_providers_latest_spec_by_default(self):
        dl, ok = self.serve(spec_bytes(["id"]))
        with dl, ok:
            report = check_changes(self.root, "example")
        self.assertEqual(self.calls[0][0], LATEST_URL)
        self.assertEqual(report["latest"]["source"], LATEST_URL)
        self.assertFalse(report["latest"]["from_cache"])
        self.assertEqual(report["latest"]["info_version"], "v-id")
        self.assertEqual([f["detail"] for f in report["findings"]], ["Response property name removed"])

    def test_second_pull_revalidates_and_reuses_the_cache(self):
        dl, ok = self.serve(spec_bytes(["id"]))
        with dl, ok:
            check_changes(self.root, "example")
            report = check_changes(self.root, "example")
        self.assertEqual(self.calls[1][1].get("If-None-Match"), '"v1"')
        self.assertTrue(report["latest"]["from_cache"])
        self.assertEqual(len(report["findings"]), 1)

    def test_offline_uses_cache_and_fails_without_one(self):
        with patch.object(fetch, "validate_url", side_effect=lambda u: u), self.assertRaises(SpakonaError) as ctx:
            check_changes(self.root, "example", offline=True)
        self.assertEqual(ctx.exception.code, "not_cached")
        dl, ok = self.serve(spec_bytes(["id"]))
        with dl, ok:
            check_changes(self.root, "example")
        with patch.object(fetch, "_download", side_effect=AssertionError("network used")), patch.object(fetch, "validate_url", side_effect=lambda u: u):
            report = check_changes(self.root, "example", offline=True)
        self.assertTrue(report["latest"]["from_cache"])

    def test_explicit_latest_url_and_missing_source(self):
        dl, ok = self.serve(spec_bytes(["id", "name"]))
        with dl, ok:
            report = check_changes(self.root, "example", "https://mirror.example.com/spec.json")
        self.assertEqual(self.calls[0][0], "https://mirror.example.com/spec.json")
        self.assertEqual(report["findings"], [])
        old = self.root / "old.json"
        save_baseline(self.root, "plain", old)
        with self.assertRaises(SpakonaError) as ctx:
            check_changes(self.root, "plain")
        self.assertEqual(ctx.exception.code, "no_latest_spec")

    def test_baseline_from_url(self):
        dl, ok = self.serve(spec_bytes(["id", "name", "kind"]), etag='"b"')
        with dl, ok:
            result = save_baseline(self.root, "pinned", "https://specs.example.com/v2024.json", provider="example")
        self.assertEqual(result["source"], "https://specs.example.com/v2024.json")
        self.assertEqual(result["provider"], "example")

    def test_provider_latest_spec_url_must_be_https(self):
        (self.root / ".spakona" / "providers" / "example.json").write_text(json.dumps({"schema_version": 1, "id": "example", "name": "Example", "api_hosts": ["api.example.com"], "latest_spec_url": "http://specs.example.com/a.json"}))
        with self.assertRaises(SpakonaError):
            load_providers(self.root)


class UrlSafetyTest(unittest.TestCase):
    def test_rejects_unsafe_urls(self):
        for url in ["http://specs.example.com/a.json", "https://user:pw@specs.example.com/a.json", "https://127.0.0.1/a.json", "https://10.0.0.5/a.json", "https://[::1]/a.json", "file:///etc/passwd"]:
            with self.assertRaises(fetch.FetchError, msg=url):
                fetch.validate_url(url)

    def test_rejects_hosts_resolving_to_private_addresses(self):
        with patch.object(fetch, "_proxied", return_value=False), patch.object(fetch.socket, "getaddrinfo", return_value=[(None, None, None, None, ("192.168.1.10", 443))]):
            with self.assertRaises(fetch.FetchError):
                fetch.validate_url("https://internal.example.com/a.json")

    def test_size_limit(self):
        class Response:
            status = 200
            headers = {"Content-Length": "999"}
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n): return b"x" * n
        with patch.object(fetch.urllib.request.OpenerDirector, "open", return_value=Response()):
            with self.assertRaises(fetch.FetchError) as ctx:
                fetch._download("https://specs.example.com/a.json", {}, 10)
        self.assertEqual(ctx.exception.code, "spec_too_large")


if __name__ == "__main__":
    unittest.main()
