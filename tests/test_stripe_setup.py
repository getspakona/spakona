"""spakona init stripe: version detection, the saved baseline, renamed SDK methods, and webhook payload versions."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import helpers  # noqa: F401  (turns telemetry off)
from spakona import cli, fetch, stripe_setup
from spakona.core import SpakonaError, check_changes, scan_repository
from spakona.mcp import _tool
from spakona.stripe_data import API_VERSIONS, LAST_SDK
from spakona.stripe_sdk import sdk_operations


def obj(name, props, operations=()):
    return {"type": "object", "properties": {p: {"type": "string"} for p in props}, "x-stripeResource": {"class_name": name}, "x-stripeOperations": list(operations)}


def event(kind, schema):
    return {"type": "object", "properties": {"object": {"$ref": f"#/components/schemas/{schema}"}}, "x-stripeEvent": {"type": kind}}


def spec(version, invoice, subscription, upcoming=False):
    def get(schema):
        return {"get": {"responses": {"200": {"description": "OK", "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema}"}}}}}}}
    paths = {"/v1/invoices/{invoice}": get("invoice")}
    if upcoming:
        paths["/v1/invoices/upcoming"] = get("invoice")
    ops = [{"method_name": "retrieve", "method_on": "service", "operation": "get", "path": "/v1/invoices/{invoice}"}]
    return {"openapi": "3.0.0", "info": {"title": "Stripe API", "version": version}, "servers": [{"url": "https://api.stripe.com/"}], "paths": paths,
            "components": {"schemas": {"invoice": obj("Invoice", invoice, ops), "subscription": obj("Subscription", subscription),
                                       "invoice.paid": event("invoice.paid", "invoice"),
                                       "customer.subscription.updated": event("customer.subscription.updated", "subscription")}}}


ACACIA = spec("2025-02-24.acacia", ["id", "subscription"], ["id", "current_period_end"], upcoming=True)
BASIL = spec("2025-03-31.basil", ["id", "subscription", "parent"], ["id"])  # the SDK spec really does keep invoice.subscription
LATEST = spec("2026-12-16.endive", ["id", "subscription", "parent"], ["id"])
SPECS = {stripe_setup.spec_url("2025-02-24.acacia"): ACACIA, stripe_setup.spec_url("2025-03-31.basil"): BASIL,
         stripe_setup.PROVIDER["latest_spec_url"]: LATEST}

CLIENT = "import Stripe from 'stripe';\nexport const stripe = new Stripe(process.env.KEY!{options});\n"
WEBHOOK = """import Stripe from 'stripe';
import { stripe } from './client';
import { onSub } from './handlers';
export function hook(body: string, sig: string) {
  const event = stripe.webhooks.constructEvent(body, sig, 's');
  switch (event.type) {
    case 'invoice.paid': {
      const invoice = event.data.object;
      console.log(invoice.subscription);
      break;
    }
    case 'customer.subscription.updated':
      onSub(event.data.object as Stripe.Subscription);
      break;
    default: {
      const other = event.data.object;
      console.log(other.subscription);
    }
  }
}
"""
HANDLER = "import type { Stripe } from '@acme/billing';\nexport function onSub(sub: Stripe.Subscription) { return sub.current_period_end; }\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.requests = []

        def download(url, headers, limit):
            self.requests.append(url)
            if url not in SPECS:
                raise fetch.FetchError("fetch_failed", f"{url} returned HTTP 404")
            return 200, json.dumps(SPECS[url]).encode(), {}
        for target, attribute, value in ((fetch, "_download", download), (stripe_setup, "_download", download),
                                         (fetch, "validate_url", lambda u: u), (stripe_setup, "validate_url", lambda u: u)):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text))

    def client(self, options="", name="src/client.ts"):
        self.write(name, CLIENT.replace("{options}", options))

    def package(self, declared="^17.5.0", folder=""):
        self.write(f"{folder}package.json", {"name": "x", "dependencies": {"stripe": declared}})

    def code(self, *args, **kwargs):
        with self.assertRaises(SpakonaError) as ctx:
            stripe_setup.detect_version(self.root, **kwargs)
        return ctx.exception.code


class DetectTest(Base):
    def version(self):
        return stripe_setup.detect_version(self.root)["api_version"]

    def test_literal_pin(self):
        self.client(", { apiVersion: '2024-06-20' as any }")
        found = stripe_setup.detect_version(self.root)
        self.assertEqual(found["api_version"], "2024-06-20")
        self.assertIn("src/client.ts:2", found["evidence"][0])

    def test_preview_suffix_and_date_only(self):
        self.client(", { apiVersion: '2025-03-31; some_beta=v1' }")
        self.assertEqual(self.version(), "2025-03-31.basil")

    def test_constant_from_another_file(self):
        self.client(", { apiVersion: STRIPE_API_VERSION }")
        self.write("src/config.ts", "export const STRIPE_API_VERSION = '2023-10-16';\n")
        self.assertEqual(self.version(), "2023-10-16")

    def test_options_or_env_are_not_guessed(self):
        for options in (", options", ", { apiVersion: process.env.STRIPE_VERSION }", ", { ...defaults }", ", { apiVersion }"):
            with self.subTest(options):
                self.client(options)
                self.package("17.7.0")
                self.assertEqual(self.code(), "api_version_not_literal")

    def test_commented_pin_is_ignored(self):
        self.client(", { /* apiVersion: '2020-08-27' */ timeout: 5 }")
        self.package("17.7.0")
        self.assertEqual(self.version(), "2025-02-24.acacia")

    def test_lockfiles_beat_the_range(self):
        locks = {
            "package-lock.json": json.dumps({"packages": {"node_modules/stripe": {"version": "18.0.0"}}}),
            "pnpm-lock.yaml": "lockfileVersion: '9.0'\n\nimporters:\n\n  .:\n    dependencies:\n      stripe:\n        specifier: ^17.5.0\n        version: 18.0.0(@types/node@20.1.0)\n\n  apps/other:\n    dependencies:\n      stripe:\n        specifier: ^14.0.0\n        version: 14.1.0\n\npackages:\n",
            "yarn.lock": "stripe@^14.0.0:\n  version \"14.1.0\"\n\n\"stripe@^17.5.0\":\n  version \"18.0.0\"\n",
            "bun.lock": "{\n  \"packages\": {\n    \"stripe\": [\"stripe@18.0.0\", \"\", {}],\n  }\n}\n",
        }
        self.client()
        self.package()
        for name, text in locks.items():
            with self.subTest(name):
                self.write(name, text)
                found = stripe_setup.detect_version(self.root)
                self.assertEqual(found["api_version"], "2025-03-31.basil")
                self.assertEqual(found["warnings"], [])
                (self.root / name).unlink()

    def test_range_without_lockfile_warns(self):
        self.client()
        self.package()
        found = stripe_setup.detect_version(self.root)
        self.assertEqual(found["api_version"], "2024-12-18.acacia")
        self.assertIn("No lockfile", found["warnings"][0])

    def test_each_service_uses_its_nearest_package(self):
        self.package("17.7.0", "a/")
        self.package("18.0.0", "b/")
        self.client(name="a/src/client.ts")
        self.client(name="b/src/client.ts")
        self.assertEqual(self.code(), "several_api_versions")

    def test_test_files_do_not_decide(self):
        self.client(", { apiVersion: '2024-06-20' }")
        self.client(", { apiVersion: '2020-08-27' }", name="tests/client.ts")
        self.assertEqual(self.version(), "2024-06-20")

    def test_old_sdk_uses_the_account_default(self):
        self.client()
        self.package("11.6.0")
        self.assertEqual(self.code(), "account_default_version")

    def test_no_stripe(self):
        self.write("src/a.ts", "export const a = 1;\n")
        self.assertEqual(self.code(), "stripe_not_found")

    def test_newer_sdk_is_looked_up(self):
        self.client()
        self.package("99.0.0")
        with patch.object(stripe_setup, "_download", return_value=(200, b"v9999\n", {})):
            self.assertEqual(stripe_setup.detect_version(self.root)["tag"], "v9999")
        self.assertEqual(self.code(offline=True), "unknown_api_version")

    def test_table_is_ordered(self):
        self.assertEqual([v for v, _, _ in API_VERSIONS], sorted(v for v, _, _ in API_VERSIONS))
        firsts = [stripe_setup._semver(s) for _, _, s in API_VERSIONS]
        self.assertEqual(firsts, sorted(firsts))
        self.assertGreaterEqual(stripe_setup._semver(LAST_SDK), firsts[-1])


class SetupTest(Base):
    def setUp(self):
        super().setUp()
        self.client(", { apiVersion: '2025-02-24.acacia' }")

    def test_cli_sets_up_and_checks(self):
        self.write("src/preview.ts", "import { stripe } from './client';\nexport async function p() {\n  const up = await stripe.invoices.retrieveUpcoming({ customer: 'c' });\n  return up.id;\n}\n")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["init", "stripe", "--repo", str(self.root)]), 0)
        text = out.getvalue()
        self.assertIn("Stripe API version: 2025-02-24.acacia", text)
        self.assertIn("GET /v1/invoices/upcoming removed", text)
        self.assertIn("src/preview.ts:3", text)
        record = json.loads((self.root / ".spakona/baselines/stripe.json").read_text())
        self.assertEqual(record["info_version"], "2025-02-24.acacia")
        self.assertNotIn("spec", record)

    def test_second_run_needs_force(self):
        stripe_setup.setup_stripe(self.root)
        with self.assertRaises(SpakonaError) as ctx:
            stripe_setup.setup_stripe(self.root)
        self.assertEqual(ctx.exception.code, "baseline_exists")
        self.assertEqual(stripe_setup.setup_stripe(self.root, api_version="2025-03-31.basil", force=True)["api_version"], "2025-03-31.basil")
        self.assertEqual(len(list((self.root / ".spakona/baselines").glob("stripe*.json"))), 2)  # the old one is archived

    def test_failure_writes_nothing(self):
        with self.assertRaises(SpakonaError):
            stripe_setup.setup_stripe(self.root, api_version="2024-06-20")  # 404 in this test
        self.assertFalse((self.root / ".spakona/providers").exists())
        self.assertFalse((self.root / ".spakona/baselines").exists())

    def test_wrong_spec_is_refused(self):
        with patch.dict(SPECS, {stripe_setup.spec_url("2025-02-24.acacia"): BASIL}), self.assertRaises(SpakonaError) as ctx:
            stripe_setup.setup_stripe(self.root)
        self.assertEqual(ctx.exception.code, "version_mismatch")

    def test_existing_provider_is_kept(self):
        self.write(".spakona/providers/payments.json", {"schema_version": 1, "id": "payments", "name": "Pay", "sdk_packages": ["stripe"], "latest_spec_url": stripe_setup.PROVIDER["latest_spec_url"]})
        self.assertEqual(stripe_setup.setup_stripe(self.root)["provider"], ".spakona/providers/payments.json")
        self.assertFalse((self.root / ".spakona/providers/stripe.json").exists())
        self.assertEqual(check_changes(self.root, "stripe")["baseline"]["provider"], "payments")

    def test_mcp_tool(self):
        self.assertEqual(_tool(self.root, "setup_stripe", {})["status"], "stripe_ready")
        with self.assertRaises(SpakonaError):
            _tool(self.root, "setup_stripe", {"force": True})

    def test_init_arguments(self):
        for argv in (["init", "--repo", str(self.root)], ["init", "stripe", "--spec", "x.json", "--repo", str(self.root)], ["init", "--spec", __file__, "--api-version", "2024-06-20", "--repo", str(self.root)]):
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(argv), 1)
            self.assertIn("invalid_arguments", err.getvalue())


class RenamedMethodTest(unittest.TestCase):
    def test_only_added_when_the_spec_has_the_endpoint(self):
        self.assertEqual(sdk_operations(ACACIA)["invoices.retrieveUpcoming"], ("GET", "/v1/invoices/upcoming"))
        self.assertNotIn("invoices.retrieveUpcoming", sdk_operations(BASIL))
        self.assertNotIn("customers.createTaxId", sdk_operations(ACACIA))

    def test_plain_spec_without_sdk_metadata_stays_empty(self):
        self.assertEqual(sdk_operations({"paths": ACACIA["paths"], "components": {"schemas": {}}}), {})


class WebhookTest(Base):
    def setUp(self):
        super().setUp()
        self.client(", { apiVersion: '2025-02-24.acacia' }")
        self.write("src/webhook.ts", WEBHOOK)
        self.write("src/handlers.ts", HANDLER)

    def check(self, **kwargs):
        result = check_changes(self.root, "stripe", **kwargs)
        return result, {(f["rule"], f["path"], f["detail"].split(" ")[1]): [f"{r['file']}:{r['line']}" for r in f["references"]] for f in result["findings"] if f["method"] in ("TYPE", "WEBHOOK")}

    def test_reads_are_found_through_event_names_and_handlers(self):
        stripe_setup.setup_stripe(self.root)
        result, found = self.check()
        self.assertEqual(found, {("object_property_removed", "Stripe.Invoice", "subscription"): ["src/webhook.ts:8"],
                                 ("object_property_removed", "Stripe.Subscription", "current_period_end"): ["src/handlers.ts:2"]})
        self.assertEqual(result["webhooks"]["payload_reads"], 2)  # not the read under default:
        self.assertIsNone(result["webhooks"]["version"])
        self.assertIn("pass --webhook-version", cli.render_check(result))
        self.assertEqual(result["coverage"]["sdk_calls"]["unmapped"], 0)  # constructEvent isn't an API call

    def test_endpoint_already_on_a_newer_version(self):
        stripe_setup.setup_stripe(self.root, webhook_version="2025-03-31.basil")
        result, found = self.check()
        self.assertEqual(found[("webhook_property_missing", "Stripe.Invoice", "subscription")], ["src/webhook.ts:8"])
        self.assertEqual(found[("webhook_property_missing", "Stripe.Subscription", "current_period_end")], ["src/handlers.ts:2"])
        self.assertNotIn(("object_property_removed", "Stripe.Invoice", "subscription"), found)  # already gone from the payload
        self.assertIn("2 fields the code reads are missing today", cli.render_check(result))
        gate = cli.ci_gate(result["findings"], fail_on_match=True, fail_on_deprecation=False, fail_on_additive=False, fail_on_nested=False)
        self.assertTrue(gate["failing"])

    def test_endpoint_left_on_an_older_version(self):
        self.client(", { apiVersion: '2025-03-31.basil' }")
        self.write("src/webhook.ts", WEBHOOK.replace("invoice.subscription", "invoice.parent"))
        stripe_setup.setup_stripe(self.root)
        _, found = self.check(webhook_version="2025-02-24.acacia")
        self.assertEqual(found[("webhook_property_missing", "Stripe.Invoice", "parent")], ["src/webhook.ts:8"])

    def test_same_version_reports_a_match(self):
        stripe_setup.setup_stripe(self.root)
        result, found = self.check(webhook_version="2025-02-24.acacia")
        self.assertFalse([k for k in found if k[0] == "webhook_property_missing"])
        self.assertIn("matches the code's", cli.render_check(result))

    def test_version_from_code_that_creates_the_endpoint(self):
        self.write("src/create.ts", "import { stripe } from './client';\nstripe.webhookEndpoints.create({ url: 'u', enabled_events: ['*'], api_version: '2025-03-31.basil' });\n")
        stripe_setup.setup_stripe(self.root)
        result, _ = self.check()
        self.assertEqual((result["webhooks"]["version"], result["webhooks"]["version_source"]), ("2025-03-31.basil", "src/create.ts:2"))

    def test_if_tests_and_direct_reads(self):
        self.write("src/webhook.ts", "import Stripe from 'stripe';\nexport function h(event: Stripe.Event) {\n  if (event.type === 'invoice.paid') {\n    return event.data.object.subscription;\n  }\n"
                                     "  if (event.type !== 'invoice.paid') {\n    return event.data.object.parent;\n  }\n  return (event.data.object as Stripe.Subscription).current_period_end;\n}\n")
        refs = {(r["line"], tuple(r["response_fields"])) for r in scan_repository(self.root)["references"] if r.get("origin") == "webhook"}
        self.assertEqual(refs, {(4, ("subscription",)), (9, ("current_period_end",))})


if __name__ == "__main__":
    unittest.main()
