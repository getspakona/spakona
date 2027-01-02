# Spakona MCP server

This plugin starts [spakona](https://github.com/getspakona/spakona)'s local MCP server in the repository you have open. Claude can then scan TypeScript code for API calls, save a baseline of an OpenAPI file, and check which call sites a newer version may break. It works for Stripe and for other APIs that publish an OpenAPI 3.x file.

For Stripe upgrades, use the [`spakona` plugin](../spakona/README.md) instead. Its report is shorter and easier for Claude to read. Use this one for other APIs, or when you want tools instead of shell commands.

## Install

You need [uv](https://docs.astral.sh/uv/). It downloads spakona 0.1.3 and its one dependency, PyYAML, from PyPI the first time the server starts.

```bash
claude plugin install spakona-mcp --marketplace getspakona/spakona
```

Then ask, for example: "Use spakona to check this repository against the latest version of the API we use. Ask me before saving a provider or baseline."

## What it reads, writes and sends

- Reads TypeScript files in the open repository only, and never runs them.
- Writes only under `.spakona/`, when `save_inventory`, `init_provider` or `save_baseline` is called. It can't replace an existing baseline.
- Downloads the OpenAPI files you or Claude name, over `https://`.
- Sends none of your code anywhere. Version 0.1.3 has no usage tracking.

Every finding is a potential break, and no findings doesn't mean the new version is compatible. On a large API such as the Stripe API, a `check_changes` result can be over 200 KB.

## Licence

Elastic License 2.0. See [LICENSE](LICENSE).
