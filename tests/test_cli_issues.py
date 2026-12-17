"""Three issues found while building the GitHub Action (CFFN-83), modelled on Stripe Basil (2025-03-31),
which removed subscription.current_period_end and kept it on subscription items.

1. Field reads on fetch()/axios results are tracked, so a fixed fetch-based call can pass.
2. Baselines are small: a URL spec is stored by reference (URL + sha256); a file is embedded compacted,
   and no absolute path is stored.
3. The text report agrees with the CI result: held-back nested findings get their own section.
"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from spakona import cli
from spakona.core import SpakonaError, check_changes, compact_spec, save_baseline, scan_repository

from helpers import write_providers

URL = "https://api.stripe.com/v1/subscriptions/sub_123"


def use(source: str) -> dict:
    """Field use of the first fetch/axios call in source."""
    from spakona.core import URL_CALL, _literal_use
    return _literal_use(source, URL_CALL.search(source))


def fn(body: str) -> str:
    return "export async function f() {\n" + body + "\n}\n"


class FetchFieldReadsTest(unittest.TestCase):
    def test_json_body_property_reads(self):
        src = fn(f"const res = await fetch('{URL}');\nif (!res.ok) throw new Error(`stripe ${{res.status}}`);\nconst sub = await res.json();\nreturn sub.items.data[0].current_period_end;")
        self.assertEqual(use(src), {"response_fields": ["items"], "result_use": "fields_read"})

    def test_destructured_body(self):
        src = fn(f"const res = await fetch('{URL}', {{ method: 'GET' }});\nconst {{ id, items: list }} = await res.json();\nreturn [id, list];")
        self.assertEqual(use(src), {"response_fields": ["id", "items"], "result_use": "fields_read"})

    def test_inline_await_json(self):
        src = fn(f"const sub = await (await fetch('{URL}')).json();\nreturn sub.status;")
        self.assertEqual(use(src), {"response_fields": ["status"], "result_use": "fields_read"})

    def test_unknown_cases_are_labelled(self):
        cases = {
            f"return fetch('{URL}');": "not_bound",
            f"const res = await fetch('{URL}');\nreturn res;": "response_passed_on",
            f"const res = await fetch('{URL}');\nconst t = await res.text();\nreturn t;": "body_not_json",
            f"const res = await fetch('{URL}');\nreturn res.json();": "body_passed_on",
            f"const res = await fetch('{URL}');\nconst sub = await res.json();\nsave(sub);\nreturn sub.id;": "body_passed_on",
            f"const sub = await fetch('{URL}').then(r => r.json());\nreturn sub.id;": "promise_chain",
        }
        for body, reason in cases.items():
            result = use(fn(body))
            self.assertEqual((result["result_use"], result.get("result_use_reason")), ("unknown", reason), body)
        # Field reads seen before the body escaped are still listed.
        self.assertEqual(use(fn(list(cases)[4]))["response_fields"], ["id"])


class AxiosFieldReadsTest(unittest.TestCase):
    def test_destructured_data(self):
        src = fn(f"const {{ data, status }} = await axios.get('{URL}');\nreturn status === 200 ? data.items : null;")
        self.assertEqual(use(src), {"response_fields": ["items"], "result_use": "fields_read"})

    def test_renamed_data(self):
        src = fn(f"const {{ data: sub }} = await axios.get('{URL}');\nreturn sub.status;")
        self.assertEqual(use(src), {"response_fields": ["status"], "result_use": "fields_read"})

    def test_response_data_reads(self):
        src = fn(f"const res = await axios.get('{URL}');\nreturn res.data.items.data[0].current_period_end;")
        self.assertEqual(use(src), {"response_fields": ["items"], "result_use": "fields_read"})

    def test_data_passed_on(self):
        src = fn(f"const res = await axios.get('{URL}');\nreturn res.data;")
        self.assertEqual(use(src)["result_use"], "unknown")


def stripe_spec(sub_props: dict, version: str) -> dict:
    """A cut-down Stripe spec: GET /v1/subscriptions/{id} returning a subscription with items."""
    return {
        "openapi": "3.0.0", "info": {"title": "Stripe API", "version": version, "description": "x" * 2000},
        "servers": [{"url": "https://api.stripe.com/"}],
        "paths": {"/v1/subscriptions/{subscription_exposed_id}": {"get": {
            "summary": "Retrieve a subscription", "description": "Long docs " * 200,
            "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/subscription"}}}}}}}},
        "components": {"schemas": {
            "subscription": {"type": "object", "description": "A subscription", "properties": sub_props},
            "subscription_item": {"type": "object", "properties": {"id": {"type": "string"}, "current_period_end": {"type": "integer"},
                                                                    "description": {"type": "string", "description": "a property named description"}}},
        }},
    }


ITEMS = {"type": "object", "properties": {"data": {"type": "array", "items": {"$ref": "#/components/schemas/subscription_item"}}}}
ACACIA = stripe_spec({"id": {"type": "string"}, "current_period_end": {"type": "integer"}, "items": ITEMS,
                      "pending_update": {"type": "object", "properties": {"expires_at": {"type": "integer"}, "billing_thresholds": {"type": "object"}}}}, "2025-02-24.acacia")
BASIL = stripe_spec({"id": {"type": "string"}, "items": ITEMS, "pending_update": {"type": "object", "properties": {"expires_at": {"type": "integer"}}}}, "2025-03-31.basil")
# Basil also changes a nested property under items, which a fixed call reads only at top level ("items").
BASIL["components"]["schemas"]["subscription_item"]["properties"]["current_period_end"] = {"type": "string"}

FETCH_BROKEN = fn(f"const res = await fetch('{URL}');\nconst sub = await res.json();\nreturn sub.current_period_end;")
FETCH_FIXED = fn(f"const res = await fetch('{URL}');\nconst sub = await res.json();\nreturn sub.items.data[0].current_period_end;")


class StripeBasilCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_providers(self.root, "stripe")
        outside = tempfile.TemporaryDirectory()  # specs live outside the repository
        self.addCleanup(outside.cleanup)
        self.specs = Path(outside.name)
        (self.specs / "acacia.json").write_text(json.dumps(ACACIA))
        (self.specs / "basil.json").write_text(json.dumps(BASIL))

    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(list(args))
        return code, out.getvalue()

    def check(self, source: str, *flags: str) -> tuple[int, str]:
        (self.root / "billing.ts").write_text(source)
        if not (self.root / ".spakona" / "baselines" / "stripe.json").exists():
            self.run_cli("baseline", "--repo", str(self.root), "--name", "stripe", "--provider", "stripe", "--spec", str(self.specs / "acacia.json"))
        return self.run_cli("check", "--repo", str(self.root), "--name", "stripe", "--latest", str(self.specs / "basil.json"), *flags)

    # Fix 1
    def test_fetch_reading_the_removed_field_fails(self):
        code, text = self.check(FETCH_BROKEN, "--fail-on-match")
        self.assertEqual(code, 2)
        self.assertIn("Response property current_period_end removed", text)
        self.assertIn("billing.ts:2 (reads current_period_end)", text)

    def test_fixed_fetch_call_passes(self):
        code, text = self.check(FETCH_FIXED, "--fail-on-match")
        self.assertEqual(code, 0, text)
        _, raw = self.check(FETCH_FIXED, "--json")
        by_detail = {f["detail"]: f["applicability"] for f in json.loads(raw)["findings"]}
        self.assertEqual(by_detail["Response property current_period_end removed"], "endpoint_match_field_not_read")
        self.assertEqual(by_detail["Response property pending_update.billing_thresholds removed"], "endpoint_match_field_not_read")

    def test_untracked_field_use_stays_conservative_and_says_so(self):
        (self.root / "view.ts").write_text("export const end = (s: any) => s.current_period_end;\n")
        code, text = self.check(fn(f"const res = await fetch('{URL}');\nreturn res.json();"), "--fail-on-match")
        self.assertEqual(code, 2)
        self.assertIn("field use unknown: parsed body is passed on or returned, flagged to be safe", text)

    # Fix 3
    def test_held_back_nested_finding_is_not_listed_as_breaking(self):
        code, text = self.check(FETCH_FIXED, "--fail-on-match")
        self.assertEqual(code, 0)
        self.assertNotIn("BREAKING", text)
        self.assertIn("0 of 3 contract changes touch fields your code is seen reading.", text)
        self.assertIn("1 nested change on endpoints you call is held back, not gating (below).", text)
        held = text.split("Held back, not gating:", 1)[1]
        self.assertIn("NESTED     GET /v1/subscriptions/{subscription_exposed_id}  Response property items.data[].current_period_end type changed", held)
        self.assertIn("CI: passing (--fail-on-match); 1 nested held back, listed above (--fail-on-nested).", text)

    def test_fail_on_nested_moves_it_back_under_breaking(self):
        code, text = self.check(FETCH_FIXED, "--fail-on-match", "--fail-on-nested")
        self.assertEqual(code, 2)
        self.assertIn("BREAKING   GET /v1/subscriptions/{subscription_exposed_id}  Response property items.data[].current_period_end type changed", text)
        self.assertNotIn("Held back", text)

    def test_without_ci_flags_nested_is_still_separate(self):
        _, text = self.check(FETCH_FIXED)
        self.assertNotIn("BREAKING", text)
        self.assertIn("Held back, not gating:", text)

    def test_json_ci_lists_held_back_ids(self):
        _, raw = self.check(FETCH_FIXED, "--fail-on-match", "--json")
        report = json.loads(raw)
        nested = [f["id"] for f in report["findings"] if f["rule"].startswith("nested_") and f["applicability"] == "endpoint_match_version_unknown"]
        self.assertEqual(report["ci"]["held_back"], nested)
        self.assertEqual(report["ci"]["nested_held_back"], 1)

    # Fix 2
    def test_file_baseline_is_compact_and_has_no_absolute_path(self):
        code, out = self.run_cli("baseline", "--repo", str(self.root), "--name", "stripe", "--provider", "stripe", "--spec", str(self.specs / "acacia.json"))
        self.assertEqual(code, 0)
        raw = (self.root / ".spakona" / "baselines" / "stripe.json").read_text()
        record = json.loads(raw)
        self.assertEqual(record["source"], "acacia.json")  # outside the repo: file name only
        self.assertNotIn(str(self.specs), raw)
        self.assertNotIn("Long docs", raw)
        self.assertLess(len(raw), len((self.specs / "acacia.json").read_text()) / 2)
        # A property that happens to be called "description" survives compaction.
        self.assertIn("description", record["spec"]["components"]["schemas"]["subscription_item"]["properties"])
        self.assertEqual(json.loads(out)["stored"], "embedded")

    def test_file_inside_repo_is_stored_relative(self):
        (self.root / "specs").mkdir()
        (self.root / "specs" / "acacia.json").write_text(json.dumps(ACACIA))
        save_baseline(self.root, "stripe", self.root / "specs" / "acacia.json")
        self.assertEqual(json.loads((self.root / ".spakona/baselines/stripe.json").read_text())["source"], "specs/acacia.json")

    def test_compaction_does_not_change_findings(self):
        (self.root / "billing.ts").write_text(FETCH_BROKEN)
        save_baseline(self.root, "stripe", self.specs / "acacia.json")
        from spakona.core import compare_specs
        full = compare_specs(ACACIA, BASIL, scan_repository(self.root), "a", "b")["findings"]
        compact = compare_specs(compact_spec(ACACIA), BASIL, scan_repository(self.root), "a", "b")["findings"]
        self.assertEqual(full, compact)

    def fake_fetch(self, body: dict):
        cache = self.root / "fake-cache.json"
        cache.write_text(json.dumps(body))
        calls = []

        def fetch(state_dir, url, *, limit, offline=False):
            calls.append(offline)
            return cache, {"sha256": None, "fetched_at": None, "checked_at": None, "from_cache": offline}
        return fetch, calls

    def test_url_baseline_is_a_small_reference(self):
        (self.root / "billing.ts").write_text(FETCH_BROKEN)
        fetch, _ = self.fake_fetch(ACACIA)
        url = "https://raw.githubusercontent.com/stripe/openapi/v1610/openapi/spec3.sdk.json"
        with patch("spakona.core.fetch_spec", fetch):
            result = save_baseline(self.root, "stripe", url, provider="stripe")
        raw = (self.root / ".spakona" / "baselines" / "stripe.json").read_text()
        record = json.loads(raw)
        self.assertEqual(result["stored"], "reference")
        self.assertLess(len(raw), 1024)
        self.assertNotIn("spec", record)
        self.assertEqual((record["schema_version"], record["source"], record["source_kind"], record["info_version"]), (2, url, "url", "2025-02-24.acacia"))
        with patch("spakona.core.fetch_spec", fetch):
            report = check_changes(self.root, "stripe", self.specs / "basil.json")
        self.assertIn("Response property current_period_end removed", [f["detail"] for f in report["findings"] if f["references"]])

    def test_url_baseline_refuses_a_changed_document(self):
        fetch, _ = self.fake_fetch(ACACIA)
        url = "https://raw.githubusercontent.com/stripe/openapi/master/openapi/spec3.sdk.json"
        with patch("spakona.core.fetch_spec", fetch):
            save_baseline(self.root, "stripe", url)
        moved, calls = self.fake_fetch(BASIL)  # master moved on
        with patch("spakona.core.fetch_spec", moved), self.assertRaises(SpakonaError) as error:
            check_changes(self.root, "stripe", self.specs / "basil.json")
        self.assertEqual(error.exception.code, "baseline_source_changed")
        self.assertIn("pinned to a tag or commit", str(error.exception))
        self.assertEqual(calls[0], True)  # tried the cache before the network

    def test_url_baseline_can_be_embedded(self):
        fetch, _ = self.fake_fetch(ACACIA)
        with patch("spakona.core.fetch_spec", fetch):
            result = save_baseline(self.root, "stripe", "https://example.test/spec.json", embed=True)
        self.assertEqual(result["stored"], "embedded")
        self.assertIn("spec", json.loads((self.root / ".spakona/baselines/stripe.json").read_text()))

    def test_schema_v1_baselines_still_load(self):
        (self.root / "billing.ts").write_text(FETCH_BROKEN)
        target = self.root / ".spakona" / "baselines" / "stripe.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"schema_version": 1, "created_at": "2026-01-01T00:00:00+00:00", "source": "/opt/specs/acacia.json",
                                      "source_sha256": "abc", "spec": ACACIA, "provider": "stripe"}, indent=2))
        report = check_changes(self.root, "stripe", self.specs / "basil.json")
        self.assertTrue(any(f["references"] for f in report["findings"]))


if __name__ == "__main__":
    unittest.main()
