"""spakona init / MCP init_provider: scaffold a provider definition from an OpenAPI document."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import helpers  # noqa: F401  (turns telemetry off)
from spakona import cli, fetch
from spakona.core import SpakonaError, check_changes, init_provider, list_providers
from spakona.mcp import _tool


def spec(title="Acme Payments API", servers=None, props=("id", "status")):
    return {"openapi": "3.1.0", "info": {"title": title, "version": "2026-01-01"},
            "servers": servers if servers is not None else [{"url": "https://api.acme.test/v1"}, {"url": "https://{region}.acme.test", "variables": {"region": {"default": "eu"}}}, {"url": "/relative"}],
            "paths": {"/charges": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": {p: {"type": "string"} for p in props}}}}}}}}}}


class InitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.spec = self.root / "acme.json"
        self.spec.write_text(json.dumps(spec()))

    def test_scaffolds_from_a_local_spec(self):
        result = init_provider(self.root, self.spec, sdk_packages=["@acme/node"])
        record = result["provider"]
        self.assertEqual(record["id"], "acme-payments")
        self.assertEqual(record["name"], "Acme Payments API")
        self.assertEqual(record["api_hosts"], ["api.acme.test", "eu.acme.test"])
        self.assertEqual(record["sdk_packages"], ["@acme/node"])
        self.assertNotIn("latest_spec_url", record)
        self.assertTrue(any("relative" in w for w in result["warnings"]))
        self.assertEqual([p["id"] for p in list_providers(self.root)["providers"]], ["acme-payments"])

    def test_refuses_to_overwrite_without_force(self):
        init_provider(self.root, self.spec)
        with self.assertRaises(SpakonaError) as ctx:
            init_provider(self.root, self.spec, name="Other", provider_id="acme-payments")
        self.assertEqual(ctx.exception.code, "provider_exists")
        self.assertEqual(init_provider(self.root, self.spec, name="Acme", provider_id="acme-payments", force=True)["provider"]["name"], "Acme")

    def test_conflicting_host_is_rolled_back(self):
        init_provider(self.root, self.spec, provider_id="acme")
        with self.assertRaises(SpakonaError):
            init_provider(self.root, self.spec, provider_id="acme-two")
        self.assertFalse((self.root / ".spakona" / "providers" / "acme-two.json").exists())

    def test_no_hosts_and_no_packages_is_an_error(self):
        self.spec.write_text(json.dumps(spec(servers=[{"url": "/v1"}])))
        with self.assertRaises(SpakonaError):
            init_provider(self.root, self.spec)
        self.assertEqual(init_provider(self.root, self.spec, sdk_packages=["acme"])["provider"]["api_hosts"], [])

    def test_url_spec_becomes_latest_and_baseline(self):
        body = json.dumps(spec()).encode()
        with patch.object(fetch, "_download", return_value=(200, body, {})), patch.object(fetch, "validate_url", side_effect=lambda u: u):
            result = init_provider(self.root, "https://specs.acme.test/openapi.json", baseline="acme")
        self.assertEqual(result["provider"]["latest_spec_url"], "https://specs.acme.test/openapi.json")
        self.assertEqual(result["baseline"]["provider"], "acme-payments")
        newer = json.dumps(spec(props=("id",))).encode()
        with patch.object(fetch, "_download", return_value=(200, newer, {})), patch.object(fetch, "validate_url", side_effect=lambda u: u):
            report = check_changes(self.root, "acme")
        self.assertEqual([f["detail"] for f in report["findings"]], ["Response property status removed"])

    def test_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["init", "--repo", str(self.root), "--spec", str(self.spec), "--id", "acme", "--sdk-package", "@acme/node"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["provider"]["id"], "acme")

    def test_mcp_tool_stays_in_the_repository_and_never_overwrites(self):
        result = _tool(self.root, "init_provider", {"spec": "acme.json", "id": "acme"})
        self.assertEqual(result["provider"]["id"], "acme")
        with self.assertRaises(SpakonaError):
            _tool(self.root, "init_provider", {"spec": "acme.json", "id": "acme"})
        with self.assertRaises(SpakonaError):
            _tool(self.root, "init_provider", {"spec": "../outside.json", "id": "x"})


if __name__ == "__main__":
    unittest.main()
