"""The CI gate: which matched findings make `check` exit 2."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import helpers  # noqa: F401  (turns telemetry off)
from spakona import cli
from spakona.cli import ci_gate


def finding(rule, severity="potential_breaking", applicability="endpoint_match_version_unknown", refs=True):
    return {"id": rule + severity + applicability, "rule": rule, "severity": severity, "applicability": applicability, "references": [{"file": "a.ts", "line": 1}] if refs else []}


class GateTest(unittest.TestCase):
    def gate(self, findings, **flags):
        options = {"fail_on_match": True, "fail_on_deprecation": False, "fail_on_additive": False, "fail_on_nested": False, **flags}
        return ci_gate(findings, **options)

    def test_nested_matches_are_held_back_by_default(self):
        result = self.gate([finding("nested_response_property_removed"), finding("nested_response_property_type_changed")])
        self.assertEqual(result["failing"], [])
        self.assertEqual(result["nested_held_back"], 2)

    def test_fail_on_nested_includes_them(self):
        result = self.gate([finding("nested_response_property_removed")], fail_on_nested=True)
        self.assertEqual(len(result["failing"]), 1)

    def test_top_level_matches_still_fail(self):
        result = self.gate([finding("response_property_removed"), finding("nested_response_property_removed")])
        self.assertEqual(result["failing"], ["response_property_removedpotential_breakingendpoint_match_version_unknown"])

    def test_unmatched_quiet_and_disabled_severities_never_fail(self):
        result = self.gate([finding("operation_removed", refs=False), finding("response_property_removed", applicability="endpoint_match_field_not_read"),
                            finding("operation_deprecated", severity="deprecation"), finding("response_enum_value_added", severity="additive", applicability="inferred_field_use_version_unknown")])
        self.assertEqual(result["failing"], [])
        self.assertEqual(len(self.gate([finding("operation_deprecated", severity="deprecation")], fail_on_deprecation=True)["failing"]), 1)


class ExitCodeTest(unittest.TestCase):
    def test_check_exit_code_and_ci_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.ts").write_text("export async function f(){ const r = await fetch('https://api.example.test/things', { method: 'GET' }); return (await r.json()).owner; }\n")
            def doc(nested):
                return {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "https://api.example.test"}],
                        "paths": {"/things": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": {"owner": {"type": "object", "properties": nested}}}}}}}}}}}
            (root / "old.json").write_text(json.dumps(doc({"id": {"type": "string"}, "email": {"type": "string"}})))
            (root / "new.json").write_text(json.dumps(doc({"id": {"type": "string"}})))
            with redirect_stdout(io.StringIO()):
                cli.main(["baseline", "--repo", tmp, "--name", "t", "--spec", str(root / "old.json")])
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["check", "--repo", tmp, "--name", "t", "--latest", str(root / "new.json"), "--fail-on-match", "--json"])
            report = json.loads(out.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(report["ci"]["nested_held_back"], 1)
            self.assertEqual([f["rule"] for f in report["findings"]], ["nested_response_property_removed"])
            with redirect_stdout(io.StringIO()):
                code = cli.main(["check", "--repo", tmp, "--name", "t", "--latest", str(root / "new.json"), "--fail-on-match", "--fail-on-nested", "--json"])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
