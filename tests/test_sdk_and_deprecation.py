import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from spakona.cli import main
from spakona.core import check_changes, compare_specs, save_baseline, scan_repository
from spakona.stripe_sdk import ModuleIndex, sdk_operations

from helpers import write_providers


def stripe_spec(paths, *, sdk=True, deprecated=()):
    spec = {"openapi": "3.0.0", "info": {"title": "Stripe excerpt", "version": "1"},
            "servers": [{"url": "https://api.stripe.com/"}], "paths": {}}
    for path, method in paths:
        spec["paths"].setdefault(path, {})[method] = {"responses": {"200": {"description": "OK"}}, **({"deprecated": True} if (path, method) in deprecated else {})}
    if sdk:
        spec["components"] = {"schemas": {
            "checkout.session": {"x-stripeResource": {"class_name": "Session", "in_package": "Checkout"},
                                 "x-stripeOperations": [{"method_name": "create", "method_on": "service", "operation": "post", "path": "/v1/checkout/sessions"}]},
            "customer": {"x-stripeResource": {"class_name": "Customer", "in_package": ""},
                         "x-stripeOperations": [{"method_name": "retrieve", "method_on": "service", "operation": "get", "path": "/v1/customers/{customer}"},
                                                {"method_name": "list_payment_methods", "method_on": "service", "operation": "get", "path": "/v1/customers/{customer}/payment_methods"},
                                                {"method_name": "delete", "method_on": "service", "operation": "delete", "path": "/v1/customers/{customer}"}]},
        }}
    return spec


class StripeResolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def calls(self):
        return [(r["file"], r["line"], r["sdk_call"], r["confidence"]) for r in scan_repository(self.root)["references"] if r["kind"] == "sdk_endpoint_call"]

    def test_named_import_through_alias_and_workspace_package(self):
        self.write("apps/web/lib/stripe.ts", "import Stripe from 'stripe';\nexport const stripe = new Stripe(process.env.KEY!, {apiVersion: '2025-01-01'});\n")
        self.write("apps/web/app/route.ts", "import { stripe } from '@/lib/stripe';\nawait stripe.customers.retrieve(id);\n")
        self.write("packages/lib/server-only/stripe/index.ts", "import { Stripe } from 'stripe';\nconst client = new Stripe(key);\nexport { client as stripe };\n")
        self.write("packages/ee/get.ts", "import { stripe as s } from '@acme/lib/server-only/stripe';\nawait s.checkout.sessions.create({});\n")
        self.assertEqual(self.calls(), [
            ("apps/web/app/route.ts", 2, "customers.retrieve", "cross_file_sdk_mapping"),
            ("packages/ee/get.ts", 2, "checkout.sessions.create", "cross_file_sdk_mapping"),
        ])

    def test_default_import_factory_class_field_annotation_and_barrel(self):
        self.write("lib/server.ts", "import Stripe from 'stripe';\nconst stripe = new Stripe(key);\nexport default stripe;\n")
        self.write("lib/sub.ts", "import stripe from './server';\nawait stripe.customers.retrieve(id);\n")
        self.write("billing/stripe.ts", "import Stripe from 'stripe';\nlet cached: Stripe | null = null;\nexport function getStripe() {\n  if (!cached) cached = new Stripe(key);\n  return cached;\n}\n")
        self.write("billing/index.ts", "export * from './stripe';\n")
        self.write("billing/sync.ts", "import { getStripe } from './index';\nconst stripe = getStripe();\nawait stripe.customers.listPaymentMethods(id);\nawait getStripe().customers.del(id);\n")
        self.write("svc/payment.ts", "import Stripe from 'stripe';\nclass P {\n  constructor() { this.stripe = new Stripe(key); }\n  go() { return this.stripe.customers.retrieve(id); }\n}\n")
        self.write("svc/injected.ts", "import type Stripe from 'stripe';\nclass C {\n  constructor(private readonly stripe: Stripe) {}\n  go() { return this.stripe.checkout.sessions.create({}); }\n}\n")
        found = {(f, chain): conf for f, _, chain, conf in self.calls()}
        self.assertEqual(found, {
            ("lib/sub.ts", "customers.retrieve"): "cross_file_sdk_mapping",
            ("billing/sync.ts", "customers.listPaymentMethods"): "cross_file_sdk_mapping",
            ("billing/sync.ts", "customers.del"): "cross_file_sdk_mapping",
            ("svc/payment.ts", "customers.retrieve"): "bounded_sdk_mapping",
            ("svc/injected.ts", "checkout.sessions.create"): "type_annotation_sdk_mapping",
        })

    def test_unrelated_and_ambiguous_clients_are_not_mapped(self):
        self.write("a/lib/stripe.ts", "import Stripe from 'stripe';\nexport const stripe = new Stripe(key);\n")
        self.write("b/lib/stripe.ts", "import Stripe from 'stripe';\nexport const stripe = new Stripe(key);\n")
        self.write("c/use.ts", "import { stripe } from '@/lib/stripe';\nawait stripe.customers.retrieve(id);\n")
        self.write("d/other.ts", "import { db } from '@/lib/db';\nawait db.customers.retrieve(id);\n")
        self.write("e/comment.ts", "import Stripe from 'stripe';\n// const s = new Stripe(k); s.customers.retrieve(id)\n")
        self.assertEqual(self.calls(), [])
        self.assertIsNone(ModuleIndex(["a/lib/stripe.ts", "b/lib/stripe.ts"]).resolve("@/lib/stripe", "c/use.ts"))

    def test_spec_sdk_metadata_maps_calls_to_contract_changes(self):
        write_providers(self.root, "stripe")
        self.write("lib/stripe.ts", "import Stripe from 'stripe';\nexport const stripe = new Stripe(key);\n")
        self.write("app.ts", "import { stripe } from './lib/stripe';\nawait stripe.checkout.sessions.create({});\nawait stripe.customers.search({});\n")
        before = stripe_spec([("/v1/checkout/sessions", "post"), ("/v1/customers/{customer}", "get")])
        after = stripe_spec([("/v1/customers/{customer}", "get")])
        self.assertEqual(sdk_operations(before)["customers.listPaymentMethods"], ("GET", "/v1/customers/{customer}/payment_methods"))
        self.assertEqual(sdk_operations(before)["customers.del"], ("DELETE", "/v1/customers/{customer}"))
        report = compare_specs(before, after, scan_repository(self.root), "a", "b")
        finding = report["findings"][0]
        self.assertEqual((finding["rule"], finding["path"], finding["applicability"]), ("operation_removed", "/v1/checkout/sessions", "endpoint_match_version_unknown"))
        self.assertEqual(finding["references"][0]["sdk_call"], "checkout.sessions.create")
        self.assertEqual(finding["references"][0]["provider"], "stripe")
        self.assertEqual(report["coverage"]["sdk_calls"], {"mapped": 1, "unmapped": 1, "spec_sdk_operations": 4})
        plain = compare_specs(stripe_spec([("/v1/checkout/sessions", "post")], sdk=False), stripe_spec([], sdk=False), scan_repository(self.root), "a", "b")
        self.assertEqual(plain["findings"][0]["references"], [])


class DeprecationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "app.ts").write_text(
            "const r = await fetch('https://api.example.test/orders/1');\nconst order = await r.json();\nreturn order.legacy_total;\n"
            "fetch('https://api.example.test/users/1');\n")

    def spec(self, *, op=False, param=False, prop=False, user_op=False):
        props = {"id": {"type": "string"}, "legacy_total": {"type": "number", **({"deprecated": True} if prop else {})}}
        order = {"parameters": [{"name": "expand", "in": "query", **({"deprecated": True} if param else {})}],
                 "responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"type": "object", "properties": props}}}}}}
        if op:
            order["deprecated"] = True
        users = {"responses": {"200": {"description": "OK"}}, **({"deprecated": True} if user_op else {})}
        return {"openapi": "3.0.0", "info": {"title": "x", "version": "1"}, "servers": [{"url": "https://api.example.test"}],
                "paths": {"/orders/{id}": {"get": order}, "/users/{id}": {"get": users}}}

    def test_newly_deprecated_items_are_flagged_and_matched_separately_from_breaking(self):
        old, new = self.root / "old.json", self.root / "new.json"
        old.write_text(json.dumps(self.spec(user_op=True)))
        new.write_text(json.dumps(self.spec(op=True, param=True, prop=True, user_op=True)))
        save_baseline(self.root, "x", old)
        report = check_changes(self.root, "x", new)
        self.assertEqual(report["status"], "deprecations_detected")
        rules = {(f["rule"], f["applicability"]) for f in report["findings"]}
        self.assertEqual(rules, {("operation_deprecated", "endpoint_match_version_unknown"),
                                 ("parameter_deprecated", "endpoint_match_version_unknown"),
                                 ("response_property_deprecated", "inferred_field_use_version_unknown")})
        self.assertTrue(all(f["severity"] == "deprecation" for f in report["findings"]))
        existing = check_changes(self.root, "x", new, include_existing_deprecations=True)
        self.assertIn(("/users/{id}", "operation_deprecated"), {(f["path"], f["rule"]) for f in existing["findings"]})
        argv = ["check", "--repo", str(self.root), "--name", "x", "--latest", str(new)]
        process = subprocess.run([sys.executable, "-m", "spakona.cli", *argv, "--fail-on-match"], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        process = subprocess.run([sys.executable, "-m", "spakona.cli", *argv, "--fail-on-deprecation"], capture_output=True, text=True)
        self.assertEqual(process.returncode, 2, process.stderr)


if __name__ == "__main__":
    unittest.main()
