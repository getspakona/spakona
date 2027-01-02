# Spakona

Before you bump your Stripe API version, see which of your TypeScript calls the change is likely to hit.

This plugin gives Claude one skill. It runs the [spakona](https://github.com/getspakona/spakona) command-line tool in your repository, compares the Stripe API version your code uses with a newer one, and reports the files and lines that read a response field the newer version changes or removes. It also says what it couldn't see. Every finding is a potential break, and an empty result doesn't mean the upgrade is safe.

## Install

Spakona needs a TypeScript repository that uses the `stripe` package. It works in Claude Code, and the skill's report filter needs Node.js.

1. Install the command-line tool, with [uv](https://docs.astral.sh/uv/) or with Python 3.11 or later:

   ```bash
   uv tool install spakona==0.1.3
   # or: pip install spakona==0.1.3
   ```

2. Install the plugin:

   ```bash
   claude plugin install spakona --marketplace getspakona/spakona
   ```

Claude asks you to do step 1 if the tool is missing. The plugin never installs it for you.

## Try it

Open Claude Code in your repository and ask:

- "What would break if we upgraded Stripe to the latest API version?"
- "Dependabot wants to bump stripe from 17 to 18. Check it before I merge."
- "We're moving our Stripe webhook endpoint to a newer API version. Which handlers read fields that go away?"

Or run `/spakona:spakona`.

## What it runs, reads, writes and sends

- **Runs:** `spakona init`, `baseline`, `check` and `explain`, one `curl` to look up the Stripe spec tag, and a short Node.js filter over the report. Your code is read, never executed.
- **Writes:** two small files under `.spakona/` in your repository, after asking you, plus a local cache. Claude offers fixes but doesn't edit your code until you agree.
- **Downloads:** the public Stripe OpenAPI files and SDK version files from `raw.githubusercontent.com`.
- **Sends:** nothing about you or your code. spakona 0.1.3 has no usage tracking. Later versions of the command-line tool may send anonymous usage data that you can turn off; [the details are listed here](https://spakona.dev/telemetry).

It needs no Stripe key and never calls your Stripe account.

## Limits

TypeScript only. Calls through your own wrappers, dynamic URLs and some injected clients aren't recognised, and the report counts them. Request parameters that Stripe has removed aren't detected yet, so check the Stripe changelog for those. Changes in behaviour that don't show up in the OpenAPI files aren't checked either.

## Help

- "spakona: command not found": do step 1 above, then start a new session.
- It can't tell which Stripe version your code runs: look up the account's default version in the Stripe Dashboard and tell Claude.
- Anything else: [open an issue](https://github.com/getspakona/spakona/issues).

## Licence

Elastic License 2.0: free to use, including at work and in commercial projects. You can't offer spakona to others as a hosted service. Spakona is an independent project, not affiliated with or endorsed by Stripe or Anthropic.
