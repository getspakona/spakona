"""Test-only provider definitions. Spakona itself ships none; users write their own."""

import json
import os
from pathlib import Path

# No test run may send usage data. tests/test_telemetry.py removes this and points spakona at a local server.
os.environ["SPAKONA_NO_TELEMETRY"] = "1"

HOSTS = {
    "stripe": (["api.stripe.com"], ["stripe"]),
    "github": (["api.github.com"], ["@octokit/rest"]),
    "twilio": (["api.twilio.com"], ["twilio"]),
    "cloudflare": (["api.cloudflare.com"], []),
    "mongodb-atlas": (["cloud.mongodb.com"], []),
}


def write_providers(root: Path, *ids: str) -> None:
    directory = Path(root) / ".spakona" / "providers"
    directory.mkdir(parents=True, exist_ok=True)
    for provider_id in ids:
        hosts, packages = HOSTS[provider_id]
        record = {"schema_version": 1, "id": provider_id, "name": provider_id.replace("-", " ").title(), "api_hosts": hosts}
        if packages:
            record["sdk_packages"] = packages
        (directory / f"{provider_id}.json").write_text(json.dumps(record))
