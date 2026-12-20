import json
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from spakona.core import SpakonaError, check_changes, compare_specs, explain_change, list_providers, load_spec, safe_path, save_baseline, save_inventory, scan_repository

from helpers import write_providers


def spec(properties=None, *, extra=False):
    paths = {
        "/orders/{id}": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": properties or {}}}}}}}}
    }
    if extra:
        paths["/unused"] = {"get": {"responses": {"200": {"description": "OK"}}}}
    return {"openapi": "3.1.0", "info": {"title": "Example", "version": "v1"}, "servers": [{"url": "https://api.example.test"}], "paths": paths}


class ProductTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "app.ts").write_text("const result = await fetch('https://api.example.test/orders/123');\n")
        # The result isn't read field by field, but other code names the removed field, so it still gates.
        (self.root / "view.ts").write_text("export const show = (order: any) => order.total;\n")
        self.old = self.root / "old.json"
        self.new = self.root / "new.json"
        self.old.write_text(json.dumps(spec({"id": {"type": "string"}, "total": {"type": "number"}}, extra=True)))
        self.new.write_text(json.dumps(spec({"id": {"type": "string"}})))

    def test_baseline_compare_and_cli(self):
        inventory = scan_repository(self.root)
        self.assertEqual(inventory["references"][0]["line"], 1)
        self.assertEqual(inventory["references"][0]["method"], "GET")
        save_inventory(self.root, inventory["scan_id"])
        saved = save_baseline(self.root, "example", self.old)
        self.assertEqual(saved["status"], "baseline_saved")
        result = check_changes(self.root, "example", self.new)
        matched = [f for f in result["findings"] if f["rule"] == "response_property_removed"]
        unused = [f for f in result["findings"] if f["rule"] == "operation_removed"]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["applicability"], "endpoint_match_version_unknown")
        self.assertEqual(matched[0]["references"][0]["file"], "app.ts")
        self.assertEqual(unused[0]["applicability"], "not_matched_in_supported_scan")
        self.assertEqual(result["status"], "changes_detected")
        self.assertEqual(result["inventory"]["confirmation"], "confirmed")
        guidance = explain_change(self.root, "example", self.new, matched[0]["id"])
        self.assertEqual(guidance["finding"]["rule"], "response_property_removed")
        self.assertEqual(guidance["verification"], "not_run")
        process = subprocess.run([sys.executable, "-m", "spakona.cli", "check", "--repo", str(self.root), "--name", "example", "--latest", str(self.new), "--fail-on-match", "--json"], capture_output=True, text=True)
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(json.loads(process.stdout)["findings"], result["findings"])

    def test_passed_on_result_with_unnamed_field_is_held_back(self):
        (self.root / "view.ts").unlink()
        save_baseline(self.root, "example", self.old)
        result = check_changes(self.root, "example", self.new)
        [matched] = [f for f in result["findings"] if f["rule"] == "response_property_removed"]
        self.assertEqual(matched["applicability"], "endpoint_match_field_not_named")
        process = subprocess.run([sys.executable, "-m", "spakona.cli", "check", "--repo", str(self.root), "--name", "example", "--latest", str(self.new), "--fail-on-match"], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout)
        self.assertIn("NOT NAMED  GET /orders/{id}  Response property total removed", process.stdout)
        self.assertIn("1 unnamed held back", process.stdout)
        strict = subprocess.run([sys.executable, "-m", "spakona.cli", "check", "--repo", str(self.root), "--name", "example", "--latest", str(self.new), "--fail-on-match", "--fail-on-unnamed"], capture_output=True, text=True)
        self.assertEqual(strict.returncode, 2, strict.stdout)
        self.assertIn("BREAKING   GET /orders/{id}  Response property total removed", strict.stdout)

    def test_field_named_in_a_template_or_sql_file_still_gates(self):
        (self.root / "view.ts").unlink()
        (self.root / "report.sql").write_text("select data->>'total' from orders;\n")
        save_baseline(self.root, "example", self.old)
        [matched] = [f for f in check_changes(self.root, "example", self.new)["findings"] if f["rule"] == "response_property_removed"]
        self.assertEqual(matched["applicability"], "endpoint_match_version_unknown")

    def test_field_named_only_in_a_comment_does_not_count(self):
        (self.root / "view.ts").write_text("// order.total used to be shown here\nexport {};\n")
        save_baseline(self.root, "example", self.old)
        [matched] = [f for f in check_changes(self.root, "example", self.new)["findings"] if f["rule"] == "response_property_removed"]
        self.assertEqual(matched["applicability"], "endpoint_match_field_not_named")

    def test_inventory_conflict_and_stale_confirmation(self):
        original = scan_repository(self.root)
        (self.root / "app.ts").write_text("const r = await fetch('https://api.example.test/orders/456');\n")
        with self.assertRaises(SpakonaError) as error:
            save_inventory(self.root, original["scan_id"])
        self.assertEqual(error.exception.code, "revision_conflict")
        current = scan_repository(self.root)
        save_inventory(self.root, current["scan_id"])
        save_baseline(self.root, "example", self.old)
        (self.root / "app.ts").write_text("const r = await fetch('https://api.example.test/orders/789');\n")
        self.assertEqual(check_changes(self.root, "example", self.new)["inventory"]["confirmation"], "stale")

    def test_simple_field_use_is_inferred_and_version_remains_unknown(self):
        (self.root / "app.ts").write_text("const response = await fetch('https://api.example.test/orders/123');\nconst order = await response.json();\nreturn order.total;\n")
        save_baseline(self.root, "example", self.old)
        result = check_changes(self.root, "example", self.new)
        finding = next(f for f in result["findings"] if f["rule"] == "response_property_removed")
        self.assertEqual(finding["applicability"], "inferred_field_use_version_unknown")
        self.assertEqual(finding["references"][0]["response_fields"], ["total"])

    def test_remaining_supported_change_rules(self):
        before = spec({"total": {"type": "number"}})
        after = spec({"total": {"type": "string"}})
        operation = after["paths"]["/orders/{id}"]["get"]
        operation["parameters"] = [{"name": "region", "in": "query", "required": True, "schema": {"type": "string"}}]
        operation["requestBody"] = {"content": {"application/json": {"schema": {"type": "object", "required": ["category"], "properties": {"category": {"type": "string"}}}}}}
        self.old.write_text(json.dumps(before))
        self.new.write_text(json.dumps(after))
        save_baseline(self.root, "example", self.old)
        rules = {item["rule"] for item in check_changes(self.root, "example", self.new)["findings"]}
        self.assertEqual(rules, {"required_parameter_added", "required_body_property_added", "response_property_type_changed"})

    def test_bad_latest_never_advances_baseline(self):
        save_baseline(self.root, "example", self.old)
        baseline = self.root / ".spakona" / "baselines" / "example.json"
        previous = baseline.read_bytes()
        self.new.write_text("openapi: [invalid")
        with self.assertRaises(SpakonaError):
            check_changes(self.root, "example", self.new)
        self.assertEqual(baseline.read_bytes(), previous)
        with self.assertRaises(SpakonaError) as error:
            save_baseline(self.root, "example", self.old)
        self.assertEqual(error.exception.code, "baseline_exists")

    def test_mcp_cannot_replace_existing_baseline_even_if_agent_requests_it(self):
        from spakona.mcp import _response

        save_baseline(self.root, "example", self.old)
        target = self.root / ".spakona" / "baselines" / "example.json"
        original = target.read_bytes()
        attempted = _response({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "save_baseline", "arguments": {"name": "example", "spec": "new.json", "replace": True}},
        }, self.root)
        self.assertTrue(attempted["result"]["isError"])
        self.assertEqual(json.loads(attempted["result"]["content"][0]["text"])["code"], "permission_denied")
        self.assertEqual(target.read_bytes(), original)

        save_baseline(self.root, "example", self.new, replace=True)
        self.assertNotEqual(target.read_bytes(), original)
        self.assertEqual(len(list(target.parent.glob("example-*.json"))), 1)

    def test_dynamic_and_sdk_usage_remain_unresolved(self):
        write_providers(self.root, "stripe")
        (self.root / "app.ts").write_text("import Stripe from 'stripe';\nfetch(url);\nfetch(`https://api.example.test/orders/${id}`);\n")
        result = scan_repository(self.root)
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual(result["references"][0]["kind"], "sdk_import")
        self.assertTrue(any(x["reason"] == "possible_dynamic_http_call" for x in result["unresolved"]))
        self.assertTrue(any(x["reason"] == "templated_http_url" for x in result["unresolved"]))

    def test_user_defined_providers_group_evidence(self):
        source = (
            "import Stripe from 'stripe';\n"
            "import { Octokit } from '@octokit/rest';\n"
            "import twilio from 'twilio';\n"
            "fetch('https://api.stripe.com/v1/customers');\n"
            "fetch('https://api.github.com/repos/example/repo');\n"
            "fetch('https://api.twilio.com/2010-04-01/Accounts.json');\n"
            "fetch('https://other.example.test/v1');\n"
        )
        (self.root / "app.ts").write_text(source)
        bare = scan_repository(self.root)
        self.assertEqual(bare["providers_defined"], 0)
        self.assertEqual(bare["third_party_dependencies"], [])
        self.assertFalse(any(ref["kind"] == "sdk_import" for ref in bare["references"]))
        self.assertEqual(bare["unidentified_hosts"], ["api.github.com", "api.stripe.com", "api.twilio.com", "other.example.test"])
        write_providers(self.root, "stripe", "github", "twilio")
        result = scan_repository(self.root)
        self.assertNotEqual(result["scan_id"], bare["scan_id"])
        self.assertEqual([item["provider"] for item in result["third_party_dependencies"]], ["github", "stripe", "twilio"])
        self.assertTrue(all(item["sdk_imports"] == 1 and item["literal_http_calls"] == 1 for item in result["third_party_dependencies"]))
        self.assertEqual(result["third_party_dependencies"][1]["definition"], ".spakona/providers/stripe.json")
        self.assertEqual(result["unidentified_hosts"], ["other.example.test"])
        text = subprocess.run([sys.executable, "-m", "spakona.cli", "scan", "--repo", str(self.root), "--text"], capture_output=True, text=True)
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("Stripe: 1 SDK import(s), 1 literal HTTP call(s)", text.stdout)
        self.assertIn("Unidentified host: other.example.test", text.stdout)
        catalog = subprocess.run([sys.executable, "-m", "spakona.cli", "providers", "--repo", str(self.root), "--json"], capture_output=True, text=True)
        self.assertEqual(catalog.returncode, 0, catalog.stderr)
        self.assertEqual([item["id"] for item in json.loads(catalog.stdout)["providers"]], ["github", "stripe", "twilio"])

    def test_shipped_stripe_example_is_a_valid_provider_definition(self):
        directory = self.root / ".spakona" / "providers"
        directory.mkdir(parents=True)
        (directory / "stripe.json").write_bytes((Path(__file__).parents[1] / "examples" / "providers" / "stripe.json").read_bytes())
        self.assertEqual([item["id"] for item in list_providers(self.root)["providers"]], ["stripe"])

    def test_invalid_provider_definitions_are_rejected(self):
        directory = self.root / ".spakona" / "providers"
        directory.mkdir(parents=True)
        bad = {
            "unknown-field": {"schema_version": 1, "id": "unknown-field", "name": "X", "api_hosts": ["api.x.test"], "qa": {}},
            "scheme-in-host": {"schema_version": 1, "id": "scheme-in-host", "name": "X", "api_hosts": ["https://api.x.test"]},
            "empty": {"schema_version": 1, "id": "empty", "name": "X"},
            "wrong-version": {"schema_version": 2, "id": "wrong-version", "name": "X", "api_hosts": ["api.x.test"]},
            "mismatch": {"schema_version": 1, "id": "other", "name": "X", "api_hosts": ["api.x.test"]},
        }
        for stem, record in bad.items():
            with self.subTest(case=stem):
                for old in directory.glob("*.json"):
                    old.unlink()
                (directory / f"{stem}.json").write_text(json.dumps(record))
                with self.assertRaises(SpakonaError) as error:
                    scan_repository(self.root)
                self.assertEqual(error.exception.code, "invalid_provider")
        for old in directory.glob("*.json"):
            old.unlink()
        (directory / "a.json").write_text(json.dumps({"schema_version": 1, "id": "a", "name": "A", "api_hosts": ["api.x.test"]}))
        (directory / "b.json").write_text(json.dumps({"schema_version": 1, "id": "b", "name": "B", "api_hosts": ["api.x.test"]}))
        with self.assertRaises(SpakonaError) as error:
            scan_repository(self.root)
        self.assertIn("claimed by both", str(error.exception))

    def test_mcp_paths_cannot_escape_root(self):
        outside = self.root.parent / "outside-spec.json"
        with self.assertRaises(SpakonaError):
            safe_path(self.root, outside)
        (self.root / ".spakona").symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(SpakonaError):
            save_baseline(self.root, "escape", self.old)

    def test_invalid_external_ref_is_rejected(self):
        self.new.write_text(json.dumps(spec({"data": {"$ref": "https://example.test/schema"}})))
        with self.assertRaises(SpakonaError) as error:
            load_spec(self.new)
        self.assertEqual(error.exception.code, "unsupported_spec")

    def test_internal_refs_drive_comparison_without_expanding_unused_cycles(self):
        before = spec()
        after = spec()
        for document, field_type in ((before, "number"), (after, "string")):
            operation = document["paths"]["/orders/{id}"]["get"]
            operation["responses"]["200"] = {"$ref": "#/components/responses/Order~1Response"}
            document["components"] = {"responses": {"Order/Response": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}}}}, "schemas": {"Order": {"type": "object", "properties": {"total": {"type": field_type}}}, "Unused": {"$ref": "#/components/schemas/Unused"}}}
        self.old.write_text(json.dumps(before))
        self.new.write_text(json.dumps(after))
        save_baseline(self.root, "example", self.old)
        result = check_changes(self.root, "example", self.new)
        self.assertEqual([item["rule"] for item in result["findings"]], ["response_property_type_changed"])
        after["components"]["responses"]["Order/Response"] = {"$ref": "#/components/responses/Order~1Response"}
        self.new.write_text(json.dumps(after))
        with self.assertRaises(SpakonaError) as error:
            check_changes(self.root, "example", self.new)
        self.assertEqual(error.exception.code, "unsupported_spec")

        before["components"]["schemas"]["Order"] = {"$ref": "#/components/schemas/Missing"}
        self.old.write_text(json.dumps(before))
        with self.assertRaises(SpakonaError) as error:
            save_baseline(self.root, "broken", self.old)
        self.assertEqual(error.exception.code, "unsupported_spec")
        self.assertFalse((self.root / ".spakona" / "baselines" / "broken.json").exists())

    def test_pinned_stripe_contract_excerpts_match_consumer_calls(self):
        fixtures = Path(__file__).parent / "fixtures"
        (self.root / "app.ts").write_text(
            "const response = await fetch('https://api.stripe.com/v1/customers/cus_123/cards/card_123');\n"
            "const card = await response.json();\n"
            "return card.iin;\n"
        )
        (self.root / "fabric.ts").write_text("fetch('https://api.stripe.com/v1/fabric/service/integration_config');\n")
        save_baseline(self.root, "stripe", fixtures / "stripe-clover-excerpt.json")
        result = check_changes(self.root, "stripe", fixtures / "stripe-dahlia-excerpt.json")
        self.assertEqual({(f["rule"], f["path"]) for f in result["findings"]}, {
            ("operation_removed", "/v1/fabric/service/integration_config"),
            ("response_property_removed", "/v1/customers/{customer}/cards/{id}"),
        })
        by_rule = {f["rule"]: f for f in result["findings"]}
        self.assertEqual(by_rule["response_property_removed"]["applicability"], "inferred_field_use_version_unknown")
        self.assertEqual(by_rule["operation_removed"]["applicability"], "endpoint_match_version_unknown")

    def test_server_base_path_matches_literal_call(self):
        (self.root / "app.ts").write_text("fetch('https://api.cloudflare.com/client/v4/zones');\n")
        old = {"openapi": "3.0.3", "info": {"title": "Example", "version": "1"}, "servers": [{"url": "https://api.cloudflare.com/client/v4"}], "paths": {"/zones": {"get": {"responses": {"200": {"description": "OK"}}}}}}
        new = {**old, "paths": {}}
        self.old.write_text(json.dumps(old))
        self.new.write_text(json.dumps(new))
        save_baseline(self.root, "cloudflare", self.old)
        result = check_changes(self.root, "cloudflare", self.new)
        self.assertEqual(result["findings"][0]["applicability"], "endpoint_match_version_unknown")

    def test_path_parameter_rename_is_not_an_operation_removal(self):
        old = spec()
        new = spec()
        new["paths"]["/orders/{orderId}"] = new["paths"].pop("/orders/{id}")
        old["paths"]["/orders/{id}"]["get"]["parameters"] = [{"name": "id", "in": "path", "required": True}]
        new["paths"]["/orders/{orderId}"]["get"]["parameters"] = [{"name": "orderId", "in": "path", "required": True}]
        self.old.write_text(json.dumps(old))
        self.new.write_text(json.dumps(new))
        save_baseline(self.root, "example", self.old)
        self.assertEqual(check_changes(self.root, "example", self.new)["findings"], [])

    def test_top_five_provider_contract_excerpts(self):
        cases = json.loads((Path(__file__).parent / "fixtures" / "provider-pairs.json").read_text())["cases"]
        write_providers(self.root, *[case["provider"] for case in cases])
        for case in cases:
            with self.subTest(provider=case["provider"]):
                (self.root / "app.ts").write_text(case["code"])
                scan = scan_repository(self.root)
                self.assertIn(case["provider"], {item["provider"] for item in scan["third_party_dependencies"]})
                self.old.write_text(json.dumps(case["before"]))
                self.new.write_text(json.dumps(case["after"]))
                save_baseline(self.root, case["provider"], self.old)
                findings = check_changes(self.root, case["provider"], self.new)["findings"]
                self.assertEqual([[item["rule"], item["path"]] for item in findings], case["expected"])
                self.assertTrue(all(item["references"] for item in findings))

    def test_stripe_customer_retrieve_maps_but_version_stays_unknown(self):
        (self.root / "app.ts").write_text(
            "import Stripe from 'stripe';\n"
            "const stripe = new Stripe(process.env.STRIPE_KEY);\n"
            "await stripe.customers.retrieve(customerId);\n"
            "await unrelated.customers.retrieve(customerId);\n"
        )
        refs = [ref for ref in scan_repository(self.root)["references"] if ref["kind"] == "sdk_endpoint_call"]
        self.assertEqual(len(refs), 1)
        self.assertIsNone(refs[0]["provider"])
        write_providers(self.root, "stripe")
        self.assertEqual([ref["provider"] for ref in scan_repository(self.root)["references"] if ref["kind"] == "sdk_endpoint_call"], ["stripe"])
        self.assertEqual((refs[0]["method"], refs[0]["path"], refs[0]["api_version"]),
                         ("GET", "/v1/customers/{customer}", None))
        before = {"openapi": "3.0.0", "info": {"title": "Stripe excerpt", "version": "1"},
                  "servers": [{"url": "https://api.stripe.com"}],
                  "paths": {"/v1/customers/{customer}": {"get": {"responses": {"200": {"description": "OK"}}}}}}
        after = {**before, "paths": {}}
        finding = compare_specs(before, after, scan_repository(self.root), "old", "new")["findings"][0]
        self.assertEqual(finding["applicability"], "endpoint_match_version_unknown")

    def test_unbound_sdk_call_does_not_map(self):
        (self.root / "app.ts").write_text(
            "import Stripe from 'stripe';\n"
            "await stripe.customers.retrieve(customerId);\n"
            "await unknown.customers.retrieve(customerId);\n"
        )
        self.assertFalse(any(ref["kind"] == "sdk_endpoint_call" for ref in scan_repository(self.root)["references"]))

    def test_sdk_examples_in_comments_do_not_map(self):
        (self.root / "app.ts").write_text(
            "import Stripe from 'stripe';\n"
            "// const stripe = new Stripe(key); await stripe.customers.retrieve('cus_1');\n"
            "/* const sample = new Stripe(key);\nawait sample.customers.retrieve('cus_1'); */\n"
            "const note = 'https://api.stripe.com/v1/customers/cus_1';\n"
        )
        self.assertFalse(any(ref["kind"] == "sdk_endpoint_call" for ref in scan_repository(self.root)["references"]))

    def test_mcp_round_trip(self):
        request = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "scan_dependencies", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "save_baseline", "arguments": {"name": "example", "spec": "old.json"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "check_changes", "arguments": {"name": "example", "latest": "new.json"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "save_baseline", "arguments": {"name": "escape", "spec": "../outside.json"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "list_providers", "arguments": {}}},
        ]
        process = subprocess.run([sys.executable, "-m", "spakona.mcp", "--root", str(self.root)], input="\n".join(json.dumps(x) for x in request) + "\n", capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        responses = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([x["id"] for x in responses], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(len(responses[1]["result"]["tools"]), 7)
        self.assertEqual(responses[2]["result"]["structuredContent"]["references"][0]["file"], "app.ts")
        self.assertEqual(responses[4]["result"]["structuredContent"]["status"], "changes_detected")
        self.assertTrue(responses[5]["result"]["isError"])
        self.assertEqual(json.loads(responses[5]["result"]["content"][0]["text"])["code"], "permission_denied")
        self.assertEqual(responses[6]["result"]["structuredContent"]["providers"], [])


if __name__ == "__main__":
    unittest.main()
