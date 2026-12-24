"""The agent skill must only name flags, applicability values and report fields that spakona has."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "spakona" / "SKILL.md"


@unittest.skipUnless(SKILL.exists(), "skills/ is not in the sdist")
class SkillTest(unittest.TestCase):
    def setUp(self):
        self.text = SKILL.read_text(encoding="utf-8")
        self.source = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "spakona").glob("*.py"))

    def test_frontmatter(self):
        self.assertTrue(self.text.startswith("---\nname: spakona\ndescription: "))
        description = re.search(r"^description: (.+)$", self.text, re.M).group(1)
        self.assertLessEqual(len(description), 1024)

    def test_flags_exist(self):
        for flag in set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", self.text)):
            self.assertIn(f'"{flag}"', self.source, flag)

    def test_report_names_exist(self):
        for name in ("ci", "failing", "held_back", "response_fields", "result_use", "possible_wrapper_calls", "unresolved",
                     "files_scanned", "sdk_calls", "unmapped", "sdk_typed_value", "sdk_endpoint_call", "literal_http",
                     "inferred_field_use_", "endpoint_match_", "info_version"):
            self.assertIn(name, self.text)
            self.assertIn(name, self.source, name)


if __name__ == "__main__":
    unittest.main()
