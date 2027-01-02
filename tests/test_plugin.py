"""The Claude plugins must match the marketplace file and pin one spakona version."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"
SKILL = PLUGINS / "spakona" / "skills" / "spakona" / "SKILL.md"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@unittest.skipUnless(PLUGINS.exists(), "plugins/ is not in the sdist")
class PluginTest(unittest.TestCase):
    def test_marketplace_lists_every_plugin(self):
        entries = load(ROOT / ".claude-plugin" / "marketplace.json")["plugins"]
        self.assertEqual({e["name"] for e in entries}, {p.name for p in PLUGINS.iterdir() if p.is_dir()})
        for entry in entries:
            folder = ROOT / entry["source"]
            self.assertEqual(load(folder / ".claude-plugin" / "plugin.json")["name"], entry["name"])
            self.assertEqual((folder / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())

    def test_one_pinned_version(self):
        texts = [PLUGINS / "spakona" / "README.md", PLUGINS / "spakona-mcp" / ".mcp.json"]
        pins = {pin for path in texts for pin in re.findall(r"spakona==([\d.]*\d)", path.read_text(encoding="utf-8"))}
        self.assertEqual(len(pins), 1, pins)

    def test_directory_plugin_runs_nothing_by_itself(self):
        # Claude's directory refuses hooks and local MCP servers from organizations it hasn't verified.
        for name in (".mcp.json", "hooks", "bin", "scripts"):
            self.assertFalse((PLUGINS / "spakona" / name).exists(), name)
        self.assertNotRegex(SKILL.read_text(encoding="utf-8"), r"uvx|pip install|uv tool|!`")


if __name__ == "__main__":
    unittest.main()
