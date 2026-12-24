"""The human `check` report: a clean result must say what was and wasn't seen, never "safe"."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import helpers  # noqa: F401  (turns telemetry off)
from spakona import cli


def spec(fields: dict) -> dict:
    return {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "https://api.example.test"}],
            "paths": {"/things": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {
                "schema": {"type": "object", "properties": fields}}}}}}}}}


OLD = {"id": {"type": "string"}, "owner": {"type": "string"}}
NEW = {"id": {"type": "string"}}
CALL = "export async function f(){ const r = await fetch('https://api.example.test/things', { method: 'GET' }); const body = await r.json(); return body.owner; }\n"


class ReportTest(unittest.TestCase):
    def run_check(self, source: str, latest: dict, *extra: str, files: dict | None = None) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.ts").write_text(source)
            for name, text in (files or {}).items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            (root / "old.json").write_text(json.dumps(spec(OLD)))
            (root / "new.json").write_text(json.dumps(latest))
            with redirect_stdout(io.StringIO()):
                cli.main(["baseline", "--repo", tmp, "--name", "t", "--spec", str(root / "old.json")])
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["check", "--repo", tmp, "--name", "t", "--latest", str(root / "new.json"), *extra])
            return code, out.getvalue()

    def test_text_is_the_default_and_json_is_opt_in(self):
        _, text = self.run_check(CALL, spec(NEW))
        self.assertTrue(text.startswith('Baseline "t" → latest 1'))
        _, raw = self.run_check(CALL, spec(NEW), "--json")
        self.assertEqual(json.loads(raw)["findings"][0]["rule"], "response_property_removed")

    def test_match_lists_the_call_site_and_explain_command(self):
        code, text = self.run_check(CALL, spec(NEW), "--fail-on-match")
        self.assertEqual(code, 2)
        self.assertIn("1 of 1 contract change touches your code (1 breaking).", text)
        self.assertIn("app.ts:1 (reads owner)", text)
        self.assertIn("spakona explain --name t --finding-id", text)
        self.assertIn("CI: failing on 1 finding (--fail-on-match).", text)

    def test_clean_scan_shows_coverage_and_skipped_build_output(self):
        unread = "export async function f(){ return fetch('https://api.example.test/health', { method: 'GET' }); }\n"
        code, text = self.run_check(unread, spec(NEW), "--fail-on-match", files={"build/out.ts": "export const x = 1\n", "node_modules/p/i.ts": "x\n"})
        self.assertEqual(code, 0)  # information, not a failure
        self.assertIn("Scanned   1 TypeScript file · 1 call to api.example.test recognised", text)
        self.assertIn("Skipped   build/ (1 .ts file): build output, excluded by default", text)
        self.assertNotIn("node_modules", text)
        self.assertIn("wrappers or shared clients aren't seen", text)
        self.assertIn('"nothing found" is not "safe to upgrade"', text)

    def test_identical_specs_say_no_changes(self):
        _, text = self.run_check(CALL, spec(OLD))
        self.assertIn("No supported contract changes between the baseline and the latest spec.", text)
        self.assertIn("not \"safe to upgrade\"", text)

    def test_no_recognised_calls_reads_as_blind_not_clean(self):
        templated = "export const g = (id: string) => fetch(`https://api.example.test/things/${id}`);\n"
        code, text = self.run_check(templated, spec(NEW), "--fail-on-match")
        self.assertEqual(code, 0)
        self.assertIn("No calls to api.example.test recognised, so this result says nothing about your code.", text)
        self.assertIn("1 templated URL → spakona scan --text", text)
        self.assertNotIn("0 of", text)
        self.assertIn("Changes that touch no seen call: 1 breaking.", text)

    def test_wrapper_calls_are_counted_as_not_seen(self):
        wrapped = ("import { httpClient, HttpMethod } from '@activepieces/pieces-common';\n"
                   "export const a = () => httpClient.sendRequest<{ id: string }>({ method: HttpMethod.GET, url: 'https://api.example.test/things' });\n"
                   "export const b = () => httpClient\n  .sendRequest({ method: HttpMethod.POST, url: base + '/things' });\n"
                   "export const c = () => redisClient.get('k');\n")
        _, text = self.run_check(wrapped, spec(NEW))
        self.assertIn("No calls to api.example.test recognised", text)
        self.assertIn("Not seen  ~2 calls through HTTP clients or wrappers (httpClient.sendRequest 2)", text)
        self.assertIn("can't tell which ones go to this API", text)
        self.assertNotIn("redisClient", text)

    def test_mostly_wrapped_traffic_qualifies_a_clean_headline(self):
        source = ("export const h = () => fetch('https://api.example.test/health', { method: 'GET' });\n"
                  "export const a = () => httpClient.sendRequest({ url: x });\nexport const b = () => mailjetApi.get(y);\n")
        _, text = self.run_check(source, spec(NEW))
        self.assertIn("0 of 1 contract change touch calls spakona can see.", text)
        self.assertIn("But it sees only 1 call to this API, and ~2 HTTP calls here go through wrappers it doesn't follow.", text)

    def test_unresolved_labels_pluralise(self):
        dynamic = "export const f = (u: string) => fetch(u);\n"
        _, text = self.run_check(dynamic, spec(NEW), files={"b.ts": dynamic})
        self.assertIn("2 files with dynamic fetch/axios", text)


if __name__ == "__main__":
    unittest.main()
