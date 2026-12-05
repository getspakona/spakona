"""Guard: the CLI installs as spakona and the old working name never comes back."""
import re
import subprocess
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Built from parts so this file does not match its own check.
LEGACY = re.compile("|".join([
    "api" + r"[-_ ]?" + "maintainer",
    "api" + r"[-_ ]?" + "dependency" + r"[-_ ]?" + "maintainer",
]), re.IGNORECASE)


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        return [ROOT / line for line in out.splitlines() if line]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", "build", "dist", ".venv", "node_modules"}
        return [p for p in ROOT.rglob("*") if p.is_file() and not skip.intersection(p.relative_to(ROOT).parts)]


class NamingTest(unittest.TestCase):
    def test_console_scripts_are_spakona(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["name"], "spakona")
        self.assertEqual(set(project["scripts"]), {"spakona", "spakona-mcp"})
        for target in project["scripts"].values():
            self.assertTrue(target.startswith("spakona."), target)

    def test_no_legacy_name_in_tracked_files(self):
        hits = []
        for path in tracked_files():
            rel = path.relative_to(ROOT).as_posix()
            if LEGACY.search(rel):
                hits.append(rel)
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if LEGACY.search(line):
                    hits.append(f"{rel}:{number}")
        self.assertEqual(hits, [], "old working name found: " + ", ".join(hits[:20]))


if __name__ == "__main__":
    unittest.main()
