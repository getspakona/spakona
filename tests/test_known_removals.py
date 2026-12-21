import unittest

from spakona.core import _apply_known_removals


def spec(version, invoice_props):
    return {"openapi": "3.0.0", "info": {"version": version}, "paths": {},
            "components": {"schemas": {"invoice": {"type": "object", "properties": {k: {"type": "string"} for k in invoice_props}}}}}


class KnownRemovalsTest(unittest.TestCase):
    def test_invoice_subscription_dropped_when_crossing_basil(self):
        old = spec("2025-02-24.acacia", ["id", "subscription"])
        new = spec("2025-05-28.basil", ["id", "subscription", "parent"])
        patched, applied = _apply_known_removals(old, new)
        self.assertNotIn("subscription", patched["components"]["schemas"]["invoice"]["properties"])
        self.assertIn("parent", patched["components"]["schemas"]["invoice"]["properties"])
        self.assertEqual([a["property"] for a in applied], ["subscription"])
        # The caller's spec isn't changed.
        self.assertIn("subscription", new["components"]["schemas"]["invoice"]["properties"])

    def test_not_applied_when_both_sides_are_basil_or_later(self):
        old = spec("2025-05-28.basil", ["id", "subscription"])
        new = spec("2026-12-16.endive", ["id", "subscription"])
        patched, applied = _apply_known_removals(old, new)
        self.assertIs(patched, new)
        self.assertEqual(applied, [])

    def test_not_applied_without_versions_or_baseline_field(self):
        self.assertEqual(_apply_known_removals(spec("", ["subscription"]), spec("2025-05-28.basil", ["subscription"]))[1], [])
        self.assertEqual(_apply_known_removals(spec("2025-02-24.acacia", ["id"]), spec("2025-05-28.basil", ["subscription"]))[1], [])


if __name__ == "__main__":
    unittest.main()
