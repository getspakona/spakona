"""Telemetry sends only what spakona.dev/telemetry lists, never on the first run, and never after an opt-out."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (turns telemetry off for every other test)
from spakona import cli, mcp, telemetry

BASE = {"spakona_version", "python_version", "os", "arch", "interface", "$geoip_disable"}
MCP = BASE | {"$mcp_source", "$mcp_server_name", "$mcp_server_version", "$session_id", "$mcp_client_name", "$mcp_client_version", "$mcp_protocol_version"}
ALLOWED = {
    "check_started": BASE | {"latest_source"},
    "check_completed": BASE | {"duration_ms", "breaks_found", "has_breaks", "files_scanned"},
    "check_failed": BASE | {"duration_ms", "error_type"},
    "$mcp_initialize": MCP,
    "$mcp_tool_call": MCP | {"$mcp_tool_name", "$mcp_duration_ms", "$mcp_is_error", "$mcp_error_type"},
}


def spec(*fields: str) -> str:
    properties = {name: {"type": "string"} for name in fields}
    return json.dumps({"openapi": "3.0.0", "info": {"title": "Secretco", "version": "1"}, "servers": [{"url": "https://api.secretco.example"}],
                       "paths": {"/orders": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"type": "object", "properties": properties}}}}}}}}})


class TelemetryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="secret-project-")
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()
        self.config = Path(tmp.name) / "config" / "spakona" / "telemetry.json"
        (self.repo / "old.json").write_text(spec("id", "total"))
        (self.repo / "new.json").write_text(spec("id"))
        (self.repo / "secret_file.ts").write_text(
            'async function f() { const r = await fetch("https://api.secretco.example/orders"); const d = await r.json(); return d.total; }\n')

        self.received, self.delay = [], 0.0
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(test.delay)
                test.received.append((dict(self.headers), json.loads(body)))
                with contextlib.suppress(OSError):
                    self.send_response(200)
                    self.end_headers()

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        clean = {k: v for k, v in os.environ.items() if k not in {"SPAKONA_NO_TELEMETRY", "DO_NOT_TRACK", "SPAKONA_TELEMETRY_DEBUG", *telemetry._CI_VARIABLES}}
        for patch in (mock.patch.dict(os.environ, {**clean, "XDG_CONFIG_HOME": str(Path(tmp.name) / "config"), "no_proxy": "127.0.0.1"}, clear=True),
                      mock.patch.object(telemetry, "PROJECT_KEY", "phc_test"),
                      mock.patch.object(telemetry, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/i/v1/analytics/events")):
            patch.start()
            self.addCleanup(patch.stop)

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def check(self, *extra: str, latest: str = "new.json") -> tuple[int, str, str]:
        return self.run_cli("check", "--repo", str(self.repo), "--name", "secret-baseline", "--latest", str(self.repo / latest), *extra)

    def serve(self, *requests: dict, argv: tuple = ()) -> str:
        stdin = mock.Mock(buffer=io.BytesIO("".join(json.dumps(r) + "\n" for r in requests).encode()))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            mcp.main(["--root", str(self.repo), *argv])
        self.replies = [json.loads(line) for line in out.getvalue().splitlines()]
        return err.getvalue()

    LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_providers"}}

    def ready(self):
        """Get past the first run of the CLI and of the MCP server."""
        self.serve(self.LIST)
        self.run_cli("baseline", "--repo", str(self.repo), "--name", "secret-baseline", "--spec", str(self.repo / "old.json"))
        self.assertEqual(self.received, [])

    def events(self) -> list[dict]:
        return [body["batch"][0] for _, body in self.received]

    # --- what is sent

    def test_first_run_prints_the_notice_and_sends_nothing(self):
        self.ready()
        self.assertTrue(json.loads(self.config.read_text())["notice_shown"])
        _, _, err = self.check()
        self.assertNotIn("anonymous usage data", err)
        self.assertEqual([e["event"] for e in self.events()], ["check_started", "check_completed"])

    def test_notice_goes_to_stderr_once_and_leaves_json_clean(self):
        with mock.patch.dict(os.environ, {"SPAKONA_NO_TELEMETRY": "1"}):
            self.run_cli("baseline", "--repo", str(self.repo), "--name", "secret-baseline", "--spec", str(self.repo / "old.json"))
        _, out, err = self.check("--json")
        json.loads(out)
        self.assertIn("spakona telemetry disable", err)
        self.assertEqual(self.received, [])
        self.assertEqual(self.check("--json")[2], "")

    def test_mcp_gives_its_notice_in_the_first_good_tool_result(self):
        self.run_cli("providers", "--repo", str(self.repo))  # The CLI's notice doesn't count for the MCP server.
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        failing = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope"}}
        self.serve(initialize)  # No tool result, so no notice yet.
        self.assertEqual(self.serve(initialize, failing, self.LIST, self.LIST), "")
        _, failed, first, second = [reply["result"] for reply in self.replies]
        self.assertNotIn("telemetry_notice", failed["content"][0]["text"])
        self.assertIn("spakona telemetry disable", first["structuredContent"]["telemetry_notice"])
        self.assertEqual(json.loads(first["content"][0]["text"]), first["structuredContent"])
        self.assertNotIn("telemetry_notice", second["structuredContent"])
        self.assertEqual(self.received, [])
        self.serve(initialize, self.LIST)
        self.assertNotIn("telemetry_notice", self.replies[1]["result"]["structuredContent"])
        self.assertEqual([e["event"] for e in self.events()], ["$mcp_initialize", "$mcp_tool_call"])

    def test_no_mcp_notice_when_telemetry_is_off(self):
        self.serve(self.LIST, argv=("--no-telemetry",))
        self.assertNotIn("telemetry_notice", self.replies[0]["result"]["structuredContent"])
        self.assertFalse(self.config.exists())

    def test_check_events_hold_only_the_listed_properties(self):
        self.ready()
        code, _, _ = self.check("--fail-on-match")
        self.assertEqual(code, 2)
        started, completed = self.events()
        self.assertEqual(started["properties"]["latest_source"], "file")
        self.assertEqual((completed["properties"]["breaks_found"], completed["properties"]["has_breaks"], completed["properties"]["files_scanned"]), (1, True, 1))
        self.assertEqual(started["distinct_id"], completed["distinct_id"])
        self.assert_private()

    def test_failed_check_sends_the_error_code_not_the_message(self):
        self.ready()
        (self.repo / "bad.json").write_text("{}")
        code, _, _ = self.check(latest="bad.json")
        self.assertEqual(code, 1)
        self.assertEqual([e["event"] for e in self.events()], ["check_started", "check_failed"])
        self.assertRegex(self.events()[1]["properties"]["error_type"], r"^[a-z_]+$")
        with mock.patch.object(cli, "check_changes", side_effect=RuntimeError("/secret/path")), self.assertRaises(RuntimeError):
            self.check()
        self.assertEqual(self.events()[-1]["properties"]["error_type"], "RuntimeError")
        self.assert_private()

    def test_mcp_events_never_hold_arguments_or_results(self):
        self.ready()
        self.serve(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "clientInfo": {"name": "claude-code", "version": "2.1.0"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "check_changes", "arguments": {"name": "secret-baseline", "latest": "new.json"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "check_changes", "arguments": {"name": "secret-missing", "latest": "new.json"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "secret_tool_name", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "check_changes", "arguments": {"name": "secret-baseline", "latest": "new.json", "offline": True}}})
        self.assertEqual([e["event"] for e in self.events()], ["$mcp_initialize", "$mcp_tool_call", "$mcp_tool_call"])
        _, good, bad = self.events()
        self.assertEqual((good["properties"]["$mcp_tool_name"], good["properties"]["$mcp_is_error"], good["properties"]["$mcp_client_name"]), ("check_changes", False, "claude-code"))
        self.assertIs(bad["properties"]["$mcp_is_error"], True)
        self.assert_private()

    def test_odd_client_names_are_not_sent(self):
        self.assertEqual(telemetry.client_label("Claude Code"), "Claude Code")
        for value in ("/srv/me/client", "me@example.com", "x" * 65, "", None, {"a": 1}):
            self.assertEqual(telemetry.client_label(value), "other")

    def assert_private(self):
        for headers, body in self.received:
            text = json.dumps([headers, body]).lower()
            for private in ("secret", str(self.repo).lower(), "orders", "total\""):
                self.assertNotIn(private, text)
            [event] = body["batch"]
            self.assertLessEqual(set(event["properties"]), ALLOWED[event["event"]])
            self.assertIs(event["options"]["process_person_profile"], False)
            self.assertEqual(uuid.UUID(event["uuid"]).version, 7)
            uuid.UUID(event["distinct_id"])

    # --- when nothing is sent

    def test_every_off_switch(self):
        self.ready()
        for variable in ("SPAKONA_NO_TELEMETRY", "DO_NOT_TRACK", "CI", "GITHUB_ACTIONS"):
            with self.subTest(variable), mock.patch.dict(os.environ, {variable: "1"}):
                self.check()
                self.serve({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.check("--no-telemetry")
        self.run_cli("--no-telemetry", "check", "--repo", str(self.repo), "--name", "secret-baseline", "--latest", str(self.repo / "new.json"))
        self.check("--offline")
        self.serve({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, argv=("--no-telemetry",))
        with mock.patch.object(telemetry, "PROJECT_KEY", ""):
            self.check()
        self.assertEqual(self.received, [])
        with mock.patch.dict(os.environ, {"SPAKONA_NO_TELEMETRY": "0"}):
            self.check()
        self.assertEqual(len(self.received), 2)

    def test_disable_is_saved_and_deletes_the_id(self):
        self.ready()
        self.check()
        self.assertIn("anonymous_id", json.loads(self.config.read_text()))
        self.assertIn("Telemetry: on", self.run_cli("telemetry")[1])
        self.received.clear()
        self.assertIn("Telemetry: off", self.run_cli("telemetry", "disable")[1])
        self.assertEqual(json.loads(self.config.read_text()), {"disabled": True})
        self.check()
        self.assertEqual(self.received, [])
        self.assertIn("Telemetry: on", self.run_cli("telemetry", "enable")[1])
        self.check()
        self.assertEqual(len(self.received), 2)

    def test_disable_reaches_a_running_server(self):
        self.ready()
        usage = telemetry.Telemetry("mcp")
        self.assertTrue(usage.active)
        telemetry.set_disabled(True)
        usage.capture("$mcp_initialize", {})
        usage.close()
        self.assertEqual(self.received, [])

    def test_unreadable_settings_count_as_off(self):
        self.ready()
        for content in ("{not json", "[]"):
            self.config.write_text(content)
            self.check()
        self.assertEqual(self.received, [])

    def test_no_place_to_save_settings_means_no_telemetry(self):
        blocker = self.config.parents[1]
        blocker.write_text("a file where the config folder should be")
        for _ in range(3):
            self.check()
        self.assertEqual(self.received, [])

    def test_inactive_build_prints_and_writes_nothing(self):
        with mock.patch.object(telemetry, "PROJECT_KEY", ""):
            self.assertEqual(self.run_cli("providers", "--repo", str(self.repo))[2], "")
        self.assertFalse(self.config.exists())

    # --- it never gets in the way

    def test_slow_or_dead_endpoint_does_not_hold_up_or_change_the_result(self):
        self.ready()
        self.delay = 2.5
        begin = time.monotonic()
        code, _, err = self.check("--fail-on-match")
        self.assertLess(time.monotonic() - begin, telemetry.FLUSH_TIMEOUT + 1)
        self.assertEqual((code, err), (2, ""))
        with mock.patch.object(telemetry, "ENDPOINT", "http://127.0.0.1:1/"):
            self.assertEqual(self.check("--fail-on-match")[::2], (2, ""))

    def test_debug_prints_events_instead_of_sending_them(self):
        self.ready()
        with mock.patch.dict(os.environ, {"SPAKONA_TELEMETRY_DEBUG": "1"}):
            _, _, err = self.check()
        self.assertEqual(err.count("telemetry (not sent): "), 2)
        self.assertEqual(self.received, [])

    def test_mcp_server_publishes_its_policy(self):
        read = lambda uri: mcp._response({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": uri}}, self.repo)
        self.assertIn("SPAKONA_NO_TELEMETRY=1", read("spakona://telemetry")["result"]["contents"][0]["text"])
        self.assertEqual(read("file:///etc/passwd")["error"]["code"], -32002)
        self.assertEqual(mcp._response({"jsonrpc": "2.0", "id": 1, "method": "resources/list"}, self.repo)["result"]["resources"], mcp.RESOURCES)


if __name__ == "__main__":
    unittest.main()
