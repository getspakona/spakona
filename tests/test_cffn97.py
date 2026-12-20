"""CFFN-97: false positives and missed reads found while seeding (Cal.com, Helicone)."""

import json
import tempfile
import unittest
from pathlib import Path

from spakona.core import check_changes, compare_specs, save_baseline, scan_repository
from spakona.stripe_sdk import typed_reads

from helpers import write_providers

HEAD = "import Stripe from 'stripe';\nconst stripe = new Stripe(key);\n"


def stripe_spec(invoice_props: dict, sdk: bool = True) -> dict:
    invoice = {"type": "object", "properties": invoice_props}
    if sdk:
        invoice["x-stripeResource"] = {"class_name": "Invoice"}
        invoice["x-stripeOperations"] = [{"method_name": "retrieve", "method_on": "service", "operation": "get", "path": "/v1/invoices/{invoice}"}]
    ok = {"200": {"description": "OK", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/invoice"}}}}}
    return {"openapi": "3.0.0", "info": {"title": "Stripe API", "version": "x"}, "servers": [{"url": "https://api.stripe.com/"}],
            "paths": {"/v1/invoices/{invoice}": {"get": {"responses": ok}}},
            "components": {"schemas": {"invoice": invoice}}}


OLD = stripe_spec({"id": {"type": "string"}, "subscription_details": {"type": "object"}, "status": {"type": "string"}})
NEW = stripe_spec({"id": {"type": "string"}, "status": {"type": "string"}})


class TypedValueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_providers(self.root, "stripe")

    def findings(self, source: str, old=OLD, new=NEW) -> list[dict]:
        (self.root / "hook.ts").write_text(source)
        return compare_specs(old, new, scan_repository(self.root), "a", "b")["findings"]

    def test_webhook_payload_read_is_found(self):
        # Helicone web/pages/api/stripe/event_webhook: the read only exists on the event payload.
        src = HEAD + "export async function onEvent(event: Stripe.Event) {\n  const invoice = event.data.object as Stripe.Invoice;\n  if (invoice.status === 'draft') {\n    const orgId = invoice.subscription_details?.metadata?.orgId;\n  }\n}\n"
        [finding] = [f for f in self.findings(src) if f["rule"] == "object_property_removed"]
        self.assertEqual((finding["method"], finding["path"]), ("TYPE", "Stripe.Invoice"))
        self.assertEqual(finding["detail"], "Property subscription_details removed from invoice")
        self.assertEqual(finding["applicability"], "inferred_field_use_version_unknown")
        self.assertEqual(finding["references"][0]["line"], 4)

    def test_parameter_and_array_element_reads(self):
        # Helicone AdminManager: subscriptions.filter((sub) => sub.discount !== null)
        src = HEAD + ("function one(inv: Stripe.Invoice) {\n  return inv.subscription_details;\n}\n"
                      "function many(invoices: Stripe.Invoice[]) {\n  return invoices.filter((i) => i.subscription_details !== null);\n}\n"
                      "function loop(invoices: Stripe.Invoice[]) {\n  for (const i of invoices) {\n    log(i['subscription_details']);\n  }\n}\n")
        [finding] = [f for f in self.findings(src) if f["rule"] == "object_property_removed"]
        self.assertEqual([r["line"] for r in finding["references"]], [3, 6, 9])

    def test_typed_value_that_reads_only_kept_fields_is_quiet(self):
        src = HEAD + "function f(inv: Stripe.Invoice) {\n  return inv.status;\n}\n"
        self.assertEqual([f for f in self.findings(src) if f["rule"] == "object_property_removed"], [])

    def test_unknown_type_or_no_import_is_ignored(self):
        self.assertEqual(typed_reads("function f(x: Stripe.Nope) { return x.a; }", "a.ts", "stripe")[0]["sdk_type"], "Nope")
        src = "function f(inv: Stripe.Invoice) {\n  return inv.subscription_details;\n}\n"  # no stripe import
        self.assertEqual([f for f in self.findings(src) if f["rule"] == "object_property_removed"], [])

    def test_sdk_result_is_not_reported_twice(self):
        src = HEAD + "async function f(id: string) {\n  const inv: Stripe.Invoice = await stripe.invoices.retrieve(id);\n  return inv.subscription_details;\n}\n"
        rules = [f["rule"] for f in self.findings(src) if f["references"]]
        self.assertEqual(rules, ["response_property_removed"])

    def test_spec_without_sdk_metadata_says_so(self):
        src = HEAD + "async function f(id: string) {\n  const inv = await stripe.invoices.retrieve(id);\n  return inv.id;\n}\n"
        (self.root / "hook.ts").write_text(src)
        report = compare_specs(stripe_spec({"id": {"type": "string"}}, sdk=False), stripe_spec({"id": {"type": "string"}}, sdk=False), scan_repository(self.root), "a", "b")
        self.assertIn("spec3.sdk.json", report["coverage"]["sdk_calls"]["hint"])
        report = compare_specs(OLD, NEW, scan_repository(self.root), "a", "b")
        self.assertNotIn("hint", report["coverage"]["sdk_calls"])


class CalcomPatternsTest(unittest.TestCase):
    """Reduced copies of the Cal.com call sites that produced 12 false positives on Dec 14."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_providers(self.root, "stripe")
        (self.root / "old.json").write_text(json.dumps(OLD))
        (self.root / "new.json").write_text(json.dumps(NEW))
        save_baseline(self.root, "pinned", self.root / "old.json")

    def applicability(self) -> list[str]:
        result = check_changes(self.root, "pinned", self.root / "new.json")
        return [f["applicability"] for f in result["findings"] if f["detail"] == "Response property subscription_details removed"]

    def test_discarded_result_is_not_read(self):
        (self.root / "a.ts").write_text(HEAD + "export async function f(id: string) {\n  if (id) {\n    await stripe.invoices.retrieve(id);\n  }\n}\n")
        self.assertEqual(self.applicability(), ["endpoint_match_field_not_read"])

    def test_wrapper_whose_field_nobody_names_is_held_back(self):
        (self.root / "a.ts").write_text(HEAD + "export async function getInvoice(id: string) {\n  return await stripe.invoices.retrieve(id);\n}\n")
        self.assertEqual(self.applicability(), ["endpoint_match_field_not_named"])

    def test_wrapper_whose_field_is_read_elsewhere_still_gates(self):
        (self.root / "a.ts").write_text(HEAD + "export async function getInvoice(id: string) {\n  return await stripe.invoices.retrieve(id);\n}\n")
        (self.root / "b.ts").write_text("import { getInvoice } from './a';\nexport const meta = async (id: string) => (await getInvoice(id)).subscription_details;\n")
        self.assertEqual(self.applicability(), ["endpoint_match_version_unknown"])


if __name__ == "__main__":
    unittest.main()
