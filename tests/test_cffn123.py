"""CFFN-123: Stripe clients returned by a factory function or method (Gitpod, Neat, Cap shapes)."""

import json
import tempfile
import unittest
from pathlib import Path

from spakona.core import scan_repository

from helpers import write_providers


class FactoryClientTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write_providers(self.root, "stripe")

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def calls(self) -> list[tuple[str, int, str]]:
        refs = scan_repository(self.root)["references"]
        return [(r["file"], r["line"], r["sdk_call"]) for r in refs if r["kind"] == "sdk_endpoint_call"]

    def test_method_with_stripe_return_type(self):
        # gitpod components/server/src/billing/stripe-service.ts
        self.write("svc.ts", "import Stripe from 'stripe';\nexport class StripeService {\n  private _stripe: Stripe | undefined;\n"
                   "  private getStripe(): Stripe {\n    if (!this._stripe) {\n      this._stripe = new Stripe(key, {});\n    }\n    return this._stripe;\n  }\n"
                   "  async list() {\n    return this.getStripe().subscriptions.list({});\n  }\n"
                   "  async find() {\n    const stripe = this.getStripe();\n    const c = await stripe.customers.search({ query: 'x' });\n    return c.data;\n  }\n}\n")
        self.assertEqual([c[2] for c in self.calls()], ["subscriptions.list", "customers.search"])

    def test_method_without_annotation_that_creates_the_client(self):
        self.write("svc.ts", "import Stripe from 'stripe';\nclass S {\n  client() {\n    return new Stripe(key);\n  }\n  run() {\n    return this.client().invoices.retrieve(id);\n  }\n}\n")
        self.assertEqual([c[2] for c in self.calls()], ["invoices.retrieve"])

    def test_local_function_factory(self):
        # firecmsco/neat functions/src/index.ts
        self.write("index.ts", "import Stripe from 'stripe';\nfunction getStripe(): Stripe {\n  const key = process.env.KEY;\n  if (!key) throw new Error('no key');\n"
                   "  return new Stripe(key, { apiVersion: '2024-12-18.acacia' as any });\n}\n"
                   "export async function checkout() {\n  const stripe = getStripe();\n  const s = await stripe.checkout.sessions.create({});\n  return s.url;\n}\n")
        self.assertEqual(self.calls(), [("index.ts", 9, "checkout.sessions.create")])

    def test_arrow_factory_in_a_workspace_package(self):
        # CapSoftware/Cap packages/utils: export const stripe = () => new Stripe(...), imported as @cap/utils
        self.write("packages/utils/package.json", json.dumps({"name": "@cap/utils", "exports": {".": "./src/index.ts"}}))
        self.write("packages/utils/src/index.ts", "export * from './lib/stripe/stripe.ts';\n")
        self.write("packages/utils/src/lib/stripe/stripe.ts", "import Stripe from 'stripe';\nconst key = () => process.env.KEY ?? '';\n"
                   "export const stripe = () =>\n  new Stripe(key(), { apiVersion: '2023-10-16' });\n")
        self.write("apps/web/actions/cancel.ts", "import { stripe } from '@cap/utils';\nexport async function f(id: string) {\n"
                   "  const sub = await stripe().subscriptions.retrieve(id);\n  return sub.current_period_end;\n}\n")
        refs = [r for r in scan_repository(self.root)["references"] if r["kind"] == "sdk_endpoint_call"]
        self.assertEqual([(r["file"], r["line"], r["sdk_call"]) for r in refs], [("apps/web/actions/cancel.ts", 3, "subscriptions.retrieve")])
        self.assertEqual(refs[0]["response_fields"], ["current_period_end"])

    def test_functions_that_return_something_else_are_not_clients(self):
        self.write("a.ts", "import Stripe from 'stripe';\nfunction getConfig(): Config {\n  return { a: 1 };\n}\n"
                   "function price(): Stripe.Price {\n  return p;\n}\nexport const x = () => getConfig().customers.retrieve(id);\nexport const y = () => price().customers.retrieve(id);\n")
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
