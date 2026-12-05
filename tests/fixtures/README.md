# Stripe contract excerpts

These are small, derived QA fixtures from Stripe's public GA OpenAPI file `latest/openapi.spec3.json`. They are **not full provider snapshots**. They preserve the source's OpenAPI version, server URL, selected path and operation IDs, response schema pointer, and selected `card` properties. All other operations and schema fields were omitted. The excerpts contain no customer data.

| Excerpt | Upstream commit | Upstream Git blob SHA-1 | Excerpt SHA-256 |
| --- | --- | --- | --- |
| `stripe-clover-excerpt.json` | [`ffd326e501c613de729069ac7940ceebae6dae5b`](https://github.com/stripe/openapi/blob/ffd326e501c613de729069ac7940ceebae6dae5b/latest/openapi.spec3.json) | `fa4b0c19d68c9b513299511a4d4a277d9582bc54` | `7399b53deed4ee5fd57aa5cd6896d5dc41313fce3dca8e664398bb929b767b29` |
| `stripe-dahlia-excerpt.json` | [`9ac29c7795ab21c7711b4bc25bb2dd739552a5fa`](https://github.com/stripe/openapi/blob/9ac29c7795ab21c7711b4bc25bb2dd739552a5fa/latest/openapi.spec3.json) | `82e1824dd4202a15363a2cebee121b6a88abc810` | `19ca34272d86da95b3e2f8c5555876e7d5e963c5031f1b2a23e600bd31719295` |

In the first source, `GET /v1/fabric/service/integration_config` exists and `components.schemas.card.properties.iin` exists. In the second, that operation and property are absent; `card.id` remains. The test checks that the engine reports both deltas and links them to matching literal calls. It does not establish that a Stripe account using an older pinned API version sees either change. SDK-to-operation mapping and version applicability remain unvalidated.

`provider-pairs.json` holds four more small, derived QA pairs for GitHub REST, Twilio core, Cloudflare, and MongoDB Atlas. It preserves the selected routes, response fields, server URLs, and expected rules from pinned provider-published files. Twilio is a no-finding control. The tests define these providers themselves (see `tests/helpers.py`); spakona ships no provider definitions. These excerpts do not replace the complete provider source or prove runtime compatibility.

`accuracy-cases.json` adds 15 manually labeled consumer snippets against these five excerpt pairs. Each label says whether a specific supported contract delta should be associated with a recognized call site. The set includes wrong paths, a wrong HTTP method, unbound and custom-host SDK negatives, and a dynamic URL. The evaluator in `test_accuracy_corpus.py` checks all expected findings and call-site associations. This measures a narrow regression surface, not real-world precision or recall.

## Licences

Every excerpt here is derived from a provider-published file under a permissive licence: Stripe, GitHub and Twilio (MIT), Cloudflare (BSD-3-Clause), MongoDB Atlas (Apache-2.0). The excerpts stay under those licences, not spakona's. Each was changed by this project, keeping only the selected routes and fields. The licence texts, copyright lines and source commits are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); each case in `provider-pairs.json` also carries a `source` block.
