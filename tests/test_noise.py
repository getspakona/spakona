"""Noise guards: composed schemas, type widening, spec-only paths, and SDK result use."""
import tempfile
import unittest
from pathlib import Path

from spakona.core import compare_specs, scan_repository
from spakona.stripe_sdk import result_use

from helpers import write_providers

OBJ = {"type": "object", "properties": {"id": {"type": "string"}, "status": {"type": "string"}, "amount": {"type": "integer"}}}
DELETED = {"type": "object", "properties": {"id": {"type": "string"}, "deleted": {"type": "boolean"}}}


def spec(response_schema, *, schemas=None, extra_paths=None, body=None):
    operation = {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": response_schema}}}}}
    if body is not None:
        operation["requestBody"] = {"content": {"application/json": {"schema": body}}}
    paths = {"/v1/things/{id}": {"get": operation}}
    paths.update(extra_paths or {})
    return {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "https://api.example.test"}],
            "paths": paths, "components": {"schemas": schemas or {}}}


def rules(old, new, inventory=None, **options):
    report = compare_specs(old, new, inventory or {"references": [], "coverage": "complete"}, "a", "b", **options)
    return [(f["rule"], f["detail"]) for f in report["findings"]], report


class ComposedSchemaTest(unittest.TestCase):
    def test_response_becoming_a_union_is_not_every_property_removed(self):
        old = spec({"$ref": "#/components/schemas/thing"}, schemas={"thing": OBJ, "deleted_thing": DELETED})
        new = spec({"anyOf": [{"$ref": "#/components/schemas/thing"}, {"$ref": "#/components/schemas/deleted_thing"}]}, schemas={"thing": OBJ, "deleted_thing": DELETED})
        self.assertEqual(rules(old, new)[0], [])

    def test_property_gone_from_every_variant_is_still_reported(self):
        slim = {"type": "object", "properties": {"id": {"type": "string"}, "amount": {"type": "integer"}}}
        old = spec({"oneOf": [OBJ, DELETED]})
        new = spec({"oneOf": [slim, DELETED]})
        self.assertEqual(rules(old, new)[0], [("response_property_removed", "Response property status removed")])

    def test_allof_properties_are_merged(self):
        old = spec({"allOf": [{"type": "object", "properties": {"id": {"type": "string"}}}, {"type": "object", "properties": {"status": {"type": "string"}}}]})
        new = spec({"type": "object", "properties": {"id": {"type": "string"}, "status": {"type": "string"}}})
        self.assertEqual(rules(old, new)[0], [])

    def test_unlistable_variant_means_no_removal_guess(self):
        old = spec(OBJ)
        new = spec({"anyOf": [OBJ, {"type": "object", "additionalProperties": True}]})
        self.assertEqual(rules(old, new)[0], [])

    def test_whole_response_replaced_is_one_finding(self):
        old = spec(OBJ)
        new = spec({"type": "object", "properties": {"result": {"type": "string"}}})
        found = rules(old, new)[0]
        self.assertEqual(len(found), 1)
        self.assertIn("All 3 top-level response properties removed", found[0][1])

    def test_required_body_counts_only_what_every_variant_requires(self):
        a = {"type": "object", "required": ["kind", "card"], "properties": {}}
        b = {"type": "object", "required": ["kind", "bank"], "properties": {}}
        old = spec(OBJ, body={"type": "object", "properties": {}})
        new = spec(OBJ, body={"oneOf": [a, b]})
        self.assertEqual(rules(old, new)[0], [("required_body_property_added", "Required request property kind added")])


class TypeChangeTest(unittest.TestCase):
    def change(self, old_type, new_type):
        old = spec({"type": "object", "properties": {"value": old_type}})
        new = spec({"type": "object", "properties": {"value": new_type}})
        return rules(old, new, include_unread_additive=True)[0]

    def test_becoming_nullable_is_additive_not_a_type_change(self):
        nullable = [("response_property_became_nullable", "Response property value can now be null")]
        self.assertEqual(self.change({"type": "string"}, {"type": ["string", "null"]}), nullable)
        self.assertEqual(self.change({"type": "string"}, {"type": "string", "nullable": True}), nullable)
        self.assertEqual(self.change({"type": "string"}, {"anyOf": [{"type": "string"}, {"type": "null"}]}), nullable)

    def test_narrowing_number_to_integer_is_not_a_type_change(self):
        self.assertEqual(self.change({"type": "number"}, {"type": "integer"}), [])

    def test_real_type_change_is_reported(self):
        self.assertEqual(self.change({"type": "string"}, {"type": "integer"}), [("response_property_type_changed", "Response property value type changed: string → integer")])
        self.assertEqual(len(self.change({"type": "integer"}, {"type": "number"})), 1)


class PseudoPathTest(unittest.TestCase):
    def test_vendor_extension_path_segments_are_not_operations(self):
        pseudo = {"/v1/accounts/{account}/x-stripeParametersOverride_card/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}}
        old = spec(OBJ, extra_paths=pseudo)
        self.assertEqual(rules(old, spec(OBJ))[0], [])

    def test_ordinary_x_segment_still_counts(self):
        real = {"/v1/x-ray/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}}
        found = rules(spec(OBJ, extra_paths=real), spec(OBJ))[0]
        self.assertEqual(found, [("operation_removed", "GET /v1/x-ray/{id} removed")])


class ResultUseTest(unittest.TestCase):
    def use(self, source):
        start = source.index("stripe.")
        end = source.index("(", start) + 1
        return result_use(source, start, end)

    def test_fields_read_through_property_access(self):
        src = "async function f(){\n const sub = await stripe.subscriptions.retrieve(id, {expand: ['items']});\n if (sub.status === 'active') use(sub.items?.data);\n}\n"
        self.assertEqual(self.use(src)[:2], (["items", "status"], "fields_read"))

    def test_destructuring_lists_fields(self):
        src = "const { url, id: sessionId } = await stripe.checkout.sessions.create({});\n"
        self.assertEqual(self.use(src)[:2], (["id", "url"], "fields_read"))

    def test_escaping_results_stay_unknown(self):
        for src in ["return await stripe.subscriptions.retrieve(id);",
                    "const s = await stripe.subscriptions.retrieve(id);\nreturn s;",
                    "const s = await stripe.subscriptions.retrieve(id);\nsave(s);",
                    "const s = await stripe.subscriptions.retrieve(id);\nconst copy = {...s};",
                    "const { ...rest } = await stripe.subscriptions.retrieve(id);"]:
            self.assertEqual(self.use(src)[1], "unknown", src)

    def test_discarded_result_is_not_a_read(self):
        # Cal.com paid-apps.ts and PaymentService.ts: update/cancel called for effect only.
        for src in ["if (paid) {\n  await stripe.subscriptions.update(id, { metadata: { a } });\n}\n",
                    "await this.stripe.paymentIntents.cancel(id, { stripeAccount });\nreturn true;",
                    "try { await stripe.subscriptions.cancel(id) } catch (e) {}",
                    "x();\nstripe.customers.del(id)\nlog('done');"]:
            self.assertEqual(self.use(src), ([], "fields_read", "discarded"), src)

    def test_calls_whose_value_goes_somewhere_are_not_discarded(self):
        for src in ["return await stripe.subscriptions.retrieve(id);",
                    "const f = () => stripe.subscriptions.retrieve(id);",
                    "await stripe.subscriptions.retrieve(id)\n  .then(use);",
                    "save(await stripe.subscriptions.retrieve(id));",
                    "const all = [await stripe.subscriptions.retrieve(id)];"]:
            self.assertEqual(self.use(src)[1], "unknown", src)

    def test_existence_checks_are_not_reads(self):
        src = ("async function f(id) {\n  const s = await stripe.checkout.sessions.retrieve(id);\n  if (!s) return null;\n"
               "  if (s) log('x');\n  if (typeof s === 'object' && s !== null && s.url) go(s.url);\n  return s ? s.status : null;\n}\n")
        self.assertEqual(self.use(src), (["status", "url"], "fields_read", None))

    def test_escape_reasons(self):
        cases = {"const s = await stripe.subscriptions.retrieve(id);\nreturn { s };": "passed_on",
                 "let s = await stripe.subscriptions.retrieve(id);\ns = other;": "reassigned",
                 "const { ...rest } = await stripe.subscriptions.retrieve(id);": "spread",
                 "use(await stripe.subscriptions.retrieve(id));": "not_bound"}
        for src, reason in cases.items():
            self.assertEqual(self.use(src)[1:], ("unknown", reason), src)


class FieldNotReadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        write_providers(self.root, "stripe")

    def stripe_spec(self, props):
        return {"openapi": "3.0.0", "info": {"title": "s", "version": "1"}, "servers": [{"url": "https://api.stripe.com/"}],
                "paths": {"/v1/customers/{customer}": {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": props}}}}}}}}}

    def test_removed_field_that_the_code_never_reads(self):
        (self.root / "a.ts").write_text("import Stripe from 'stripe';\nconst stripe = new Stripe(key);\nexport async function f(id: string) {\n  const c = await stripe.customers.retrieve(id);\n  return c.email;\n}\n")
        old = self.stripe_spec({"email": {"type": "string"}, "discount": {"type": "object"}})
        new = self.stripe_spec({"email": {"type": "string"}})
        report = compare_specs(old, new, scan_repository(self.root), "a", "b")
        [finding] = report["findings"]
        self.assertEqual(finding["applicability"], "endpoint_match_field_not_read")
        self.assertEqual(len(finding["references"]), 1)

    def test_removed_field_that_the_code_reads(self):
        (self.root / "a.ts").write_text("import Stripe from 'stripe';\nconst stripe = new Stripe(key);\nexport async function f(id: string) {\n  const c = await stripe.customers.retrieve(id);\n  return c.discount;\n}\n")
        old = self.stripe_spec({"email": {"type": "string"}, "discount": {"type": "object"}})
        new = self.stripe_spec({"email": {"type": "string"}})
        report = compare_specs(old, new, scan_repository(self.root), "a", "b")
        self.assertEqual(report["findings"][0]["applicability"], "inferred_field_use_version_unknown")


if __name__ == "__main__":
    unittest.main()
