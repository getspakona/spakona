"""MCP stdio robustness: malformed input must get a JSON-RPC answer, never end the session."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from spakona import mcp

PING = {"jsonrpc": "2.0", "id": 99, "method": "ping"}
REPO = str(Path(__file__).resolve().parents[1])


def run(*lines: str, root: str) -> list[dict]:
    """Send raw lines then a ping; return every reply. The ping proves the server survived."""
    stdin = "".join(line if line.endswith("\n") else line + "\n" for line in lines) + json.dumps(PING) + "\n"
    proc = subprocess.run([sys.executable, "-m", "spakona.mcp", "--root", root], input=stdin, capture_output=True, text=True,
                          env={"PYTHONPATH": REPO, "PATH": "", "SPAKONA_NO_TELEMETRY": "1"}, timeout=60)
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert replies and replies[-1] == {"jsonrpc": "2.0", "id": 99, "result": {}}, (proc.stdout, proc.stderr)
    return replies[:-1]


class McpProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_initialize_with_null_params_does_not_crash(self):
        [reply] = run(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": None}), root=self.root)
        self.assertEqual(reply["result"]["protocolVersion"], mcp.PROTOCOL_VERSION)

    def test_initialize_returns_agent_instructions(self):
        [reply] = run(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}), root=self.root)
        self.assertIn("potential break", reply["result"]["instructions"])

    def test_non_object_params_is_invalid_params(self):
        [reply] = run(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [1]}), root=self.root)
        self.assertEqual(reply["error"]["code"], -32602)

    def test_blank_lines_are_ignored(self):
        self.assertEqual(run("", "   ", root=self.root), [])

    def test_batch_is_invalid_request_not_parse_error(self):
        [reply] = run(json.dumps([PING]), root=self.root)
        self.assertEqual(reply["error"]["code"], -32600)

    def test_garbage_is_parse_error(self):
        [reply] = run("{not json", root=self.root)
        self.assertEqual(reply["error"]["code"], -32700)

    def test_unexpected_tool_failure_is_a_tool_error(self):
        with mock.patch.object(mcp, "list_providers", side_effect=RuntimeError("boom")), mock.patch("sys.stderr"):
            reply = mcp._response({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "list_providers", "arguments": {}}}, Path(self.root))
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"])["code"], "internal_error")

    def test_write_tools_are_marked_non_destructive(self):
        for tool in mcp.TOOLS:
            hints = tool["annotations"]
            if not hints["readOnlyHint"]:
                self.assertIs(hints["destructiveHint"], False, tool["name"])


if __name__ == "__main__":
    unittest.main()
