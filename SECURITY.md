# Security policy

## Reporting a vulnerability

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Please don't open a public issue.

Include the spakona version, what an attacker could do, and steps to reproduce. You'll get an acknowledgement, and we'll tell you when a fix ships. We'll credit you unless you'd rather we didn't.

## Supported versions

Only the latest release gets security fixes while spakona is pre-1.0.

## What's in scope

spakona runs locally and reads code and specs it's pointed at. The areas where a flaw would matter most:

- **Spec fetching** (`--spec`/`--latest` URLs, `latest_spec_url`): HTTPS only, public hosts only, no embedded credentials, redirects re-checked, size and time limits. A way around any of these is in scope.
- **MCP server:** file paths must stay inside `--root`, and the server must not replace baselines or overwrite provider definitions.
- **Parsing:** OpenAPI documents and TypeScript sources are untrusted input. Crashes, hangs or unbounded memory use on crafted input are in scope.
- **Writes:** spakona writes only inside the scanned repository's `.spakona/` folder, plus its telemetry setting in `~/.config/spakona/telemetry.json`. Anything that writes elsewhere is in scope.
- **Telemetry:** only the events and properties listed at [spakona.dev/telemetry](https://spakona.dev/telemetry) may be sent, and none after an opt-out. Anything else that leaves the machine is in scope.

Out of scope: findings that are wrong without a security impact (please open a normal issue), and problems in a provider's own API or spec.
