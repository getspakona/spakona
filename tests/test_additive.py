"""Nested response changes and additive changes (new enum values, newly nullable)."""
import tempfile
import unittest
from pathlib import Path

from spakona.core import compare_specs, scan_repository

from helpers import write_providers


def doc(props, schemas=None):
    return {"openapi": "3.0.0", "info": {"title": "s", "version": "1"}, "servers": [{"url": "https://api.stripe.com/"}],
            "paths": {"/v1/customers/{customer}": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": props}}}}}}}},
            "components": {"schemas": schemas or {}}}


def obj(**props):
    return {"type": "object", "properties": props}


S = {"type": "string"}
EMPTY = {"references": [], "coverage": "complete"}


def found(old, new, inventory=EMPTY, **options):
    return [(f["rule"], f["detail"], f["severity"]) for f in compare_specs(old, new, inventory, "a", "b", **options)["findings"]]


class NestedTest(unittest.TestCase):
    def test_nested_removal_and_type_change(self):
        old = doc({"invoice_settings": obj(footer=S, rendering=obj(template=S, amount_tax_display=S))})
        new = doc({"invoice_settings": obj(footer=S, rendering=obj(template={"type": "integer"}))})
        self.assertEqual(sorted(found(old, new)), [
            ("nested_response_property_removed", "Response property invoice_settings.rendering.amount_tax_display removed", "potential_breaking"),
            ("nested_response_property_type_changed", "Response property invoice_settings.rendering.template type changed: string → integer", "potential_breaking"),
        ])

    def test_array_items_are_walked(self):
        old = doc({"tax_ids": obj(data={"type": "array", "items": obj(type=S, value=S)})})
        new = doc({"tax_ids": obj(data={"type": "array", "items": obj(type=S)})})
        self.assertEqual(found(old, new), [("nested_response_property_removed", "Response property tax_ids.data[].value removed", "potential_breaking")])

    def test_replaced_nested_object_is_one_finding(self):
        old = doc({"shipping": obj(address=obj(line1=S, city=S, country=S))})
        new = doc({"shipping": obj(address=obj(full=S))})
        [(rule, detail, _)] = found(old, new)
        self.assertEqual(rule, "nested_response_property_removed")
        self.assertIn("All 3 properties under shipping.address removed", detail)

    def test_expandable_id_is_not_a_type_change(self):
        old = doc({"price": S})
        new = doc({"price": {"anyOf": [S, obj(id=S)], "x-expansionResources": {"oneOf": [{"$ref": "#/components/schemas/price"}]}}})
        self.assertEqual(found(old, new), [])
        plain = doc({"price": {"anyOf": [S, obj(id=S)]}})
        self.assertEqual(found(old, plain)[0][0], "response_property_type_changed")

    def test_reference_cycles_terminate(self):
        schemas = {"node": obj(id=S, parent={"$ref": "#/components/schemas/node"})}
        old = doc({"tree": {"$ref": "#/components/schemas/node"}}, schemas)
        self.assertEqual(found(old, old), [])

    def test_unlistable_nested_object_suppresses_child_removals(self):
        old = doc({"metadata": obj(a=S, b=S)})
        new = doc({"metadata": {"type": "object", "additionalProperties": S}})
        self.assertEqual(found(old, new), [])


class AdditiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write_providers(self.root, "stripe")

    def inventory(self, body):
        (self.root / "a.ts").write_text(f"import Stripe from 'stripe';\nconst stripe = new Stripe(key);\nexport async function f(id: string) {{\n  const c = await stripe.customers.retrieve(id);\n  {body}\n}}\n")
        return scan_repository(self.root)

    def test_enum_value_added_where_code_reads_the_field(self):
        old = doc({"status": {"type": "string", "enum": ["active", "past_due"]}, "email": S})
        new = doc({"status": {"type": "string", "enum": ["active", "past_due", "paused"]}, "email": S})
        result = found(old, new, self.inventory("return c.status === 'active';"))
        self.assertEqual(result, [("response_enum_value_added", "Response property status has 1 new value(s): paused", "additive")])

    def test_additive_on_unread_fields_is_hidden_unless_asked(self):
        old = doc({"status": {"type": "string", "enum": ["active"]}, "email": S})
        new = doc({"status": {"type": "string", "enum": ["active", "paused"]}, "email": {"type": "string", "nullable": True}})
        inventory = self.inventory("return c.id;")
        self.assertEqual(found(old, new, inventory), [])
        report = compare_specs(old, new, inventory, "a", "b")
        self.assertEqual(report["coverage"]["additive_hidden"], 2)
        self.assertEqual(len(found(old, new, inventory, include_unread_additive=True)), 2)

    def test_free_form_string_variant_means_no_enum_finding(self):
        old = doc({"locale": {"anyOf": [{"type": "string", "enum": ["en"]}, S]}})
        new = doc({"locale": {"anyOf": [{"type": "string", "enum": ["en", "hi-IN"]}, S]}})
        self.assertEqual(found(old, new, include_unread_additive=True), [])


if __name__ == "__main__":
    unittest.main()
