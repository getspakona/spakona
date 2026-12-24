import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (turns telemetry off)
from spakona.mcp import resolve_root

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}


class McpLaunchTests(unittest.TestCase):
    def test_root_defaults_to_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            os.chdir(tmp)
            try:
                self.assertEqual(resolve_root(None), Path(tmp).resolve())
            finally:
                os.chdir(old)

    def test_default_refuses_home_and_filesystem_root(self):
        old = os.getcwd()
        try:
            for place in (Path.home(), Path("/")):
                os.chdir(place)
                with self.assertRaisesRegex(ValueError, "pass --root"):
                    resolve_root(None)
        finally:
            os.chdir(old)

    def test_explicit_root_still_allowed_anywhere(self):
        self.assertEqual(resolve_root(Path.home()), Path.home().resolve())

    def test_spakona_mcp_subcommand_speaks_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run([sys.executable, "-m", "spakona.cli", "mcp"], input=json.dumps(INIT) + "\n", capture_output=True, text=True, cwd=tmp, env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout.splitlines()[0])["result"]["serverInfo"]["name"], "spakona")


if __name__ == "__main__":
    unittest.main()
