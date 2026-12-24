"""Anonymous, opt-out usage telemetry for the CLI and the MCP server.

Every event and property is listed at https://spakona.dev/telemetry. No code, file paths, repository
names, provider names, spec URLs or spec contents are sent, and no error messages (they can hold paths).

Nothing is sent when any of these is true:
- SPAKONA_NO_TELEMETRY or DO_NOT_TRACK is set (to anything but 0), or --no-telemetry is passed
- `spakona telemetry disable` was run
- the run is in CI, or uses --offline
- the notice hasn't been given on this machine yet: the CLI prints it on its first run, and the MCP server
  puts it in its first successful tool result for the agent to pass on. That run sends nothing.
- PROJECT_KEY is empty (for forks)

Events go straight to PostHog's capture API with the standard library, so spakona needs no extra
dependency and nothing is collected by a library's defaults. SPAKONA_TELEMETRY_DEBUG=1 prints each event
to stderr instead of sending it.
"""

from __future__ import annotations

import json
import os
import platform
import queue
import re
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

# Write-only PostHog project key (phc_...). Public by design; the website uses the same project. Empty means telemetry is off.
PROJECT_KEY = "phc_Dk8u75FmgDrFfNSWuT3vuKSHmjJ4SkYPmgJrUZXLCizh"
ENDPOINT = "https://us.i.posthog.com/i/v1/analytics/events"
DETAILS_URL = "https://spakona.dev/telemetry"
REQUEST_TIMEOUT = 2.0  # seconds, per request, in a background thread
FLUSH_TIMEOUT = 1.0  # the longest a finished command waits for its events

# Each interface gives its own notice: someone who saw one may not have seen the other.
_NOTICE_KEYS = {"cli": "notice_shown", "mcp": "mcp_notice_shown"}

_CI_VARIABLES = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI", "BUILDKITE", "JENKINS_URL", "TEAMCITY_VERSION", "TF_BUILD")

NOTICE = f"""
From the next run on, spakona sends anonymous usage data: when a check or MCP tool call runs, how long it
took, how many breaking changes and files it counted, your OS, Python and spakona versions, and a random ID.
It never sends code, file paths, repository names or spec contents. Nothing was sent this time.
Details: {DETAILS_URL}
Turn it off: spakona telemetry disable, or set SPAKONA_NO_TELEMETRY=1. Powered by PostHog (posthog.com).
"""

# Goes to the agent, because nobody reads an MCP server's stderr.
MCP_NOTICE = (
    "Please tell the user once: from its next start on, the spakona MCP server sends anonymous usage data to PostHog (the name of "
    "the spakona tool called, how long it took, whether it failed and the kind of error, the MCP client's name and version, the OS, Python and "
    "spakona versions, and a random ID). It never sends code, file paths, repository names, tool arguments or results. Nothing has "
    f"been sent yet. Details: {DETAILS_URL}. To turn it off: run `spakona telemetry disable`, or set SPAKONA_NO_TELEMETRY=1 in the "
    "server's environment."
)

MCP_POLICY = f"""The spakona MCP server sends anonymous usage events to PostHog: the name of the spakona tool called, how long
it took, whether it failed and the kind of error, plus the MCP client's name and version, your OS, Python and spakona versions,
and a random ID. It never sends tool arguments, tool results,
prompts, code, file paths or repository names.
Every event is listed at {DETAILS_URL}
To turn it off: run `spakona telemetry disable`, or set SPAKONA_NO_TELEMETRY=1 in the server's environment.
"""


# --- settings ---------------------------------------------------------------------------------------------

def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base and os.path.isabs(base) else Path.home() / ".config") / "spakona" / "telemetry.json"


def _read_config() -> dict:
    """The saved settings, {} when there are none. Raises ValueError or OSError when they can't be read."""
    try:
        config = json.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(config, dict):
        raise ValueError("telemetry.json must hold a JSON object")
    return config


def _write_config(config: dict) -> None:
    target = config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, prefix=".telemetry-", delete=False) as stream:
        temp = Path(stream.name)
        stream.write(json.dumps(config, indent=2) + "\n")
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _env_on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false")


def off_reason() -> str | None:
    """Why nothing is sent, or None when telemetry is on."""
    for name in ("SPAKONA_NO_TELEMETRY", "DO_NOT_TRACK"):
        if _env_on(name):
            return f"{name} is set"
    if not PROJECT_KEY:
        return "this build has no telemetry key"
    if any(_env_on(name) for name in _CI_VARIABLES):
        return "running in CI"
    try:
        disabled = _read_config().get("disabled")
    except (OSError, ValueError, RuntimeError):
        return f"{config_path_text()} can't be read"  # It may hold an opt-out, so don't guess.
    return "turned off with `spakona telemetry disable`" if disabled else None


def config_path_text() -> str:
    try:
        return str(config_path())
    except RuntimeError:  # No home directory.
        return "telemetry.json"


def set_disabled(disabled: bool) -> None:
    """Save the choice. Turning telemetry off also deletes the random ID."""
    if disabled:
        _write_config({"disabled": True})
        return
    try:
        config = _read_config()
    except ValueError:
        config = {}
    # Running `enable` is an informed choice, so the first-run notice isn't needed.
    _write_config({**config, "disabled": False, **dict.fromkeys(_NOTICE_KEYS.values(), True)})


def anonymous_id() -> str | None:
    """The saved random ID, if there is one."""
    try:
        return str(uuid.UUID(_read_config().get("anonymous_id")))
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError):
        return None


# --- sending ----------------------------------------------------------------------------------------------

def _uuid7() -> str:
    value = (time.time_ns() // 1_000_000) << 80 | int.from_bytes(os.urandom(10), "big")
    value = value & ~(0xF << 76) | 0x7 << 76
    return str(uuid.UUID(int=value & ~(0x3 << 62) | 0x2 << 62))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _post(event: dict) -> None:
    body = json.dumps({"created_at": _now(), "batch": [event]}).encode()
    request = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
        "Authorization": f"Bearer {PROJECT_KEY}", "Content-Type": "application/json", "User-Agent": f"spakona/{__version__}",
        "PostHog-Sdk-Info": f"spakona/{__version__}", "PostHog-Request-Id": str(uuid.uuid4()), "PostHog-Attempt": "1",
        "PostHog-Request-Timestamp": _now()})
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        response.read()


class Telemetry:
    """One process's telemetry. Every method is safe to call when telemetry is off, and none of them raises."""

    def __init__(self, interface: str, *, off: bool = False):
        self.interface = interface  # "cli" or "mcp"
        self.session_id = f"ses_{_uuid7()}"
        self.client: dict = {}  # What the MCP client said about itself in initialize.
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._abandon = False  # Set when close() stops waiting: later queued events are dropped.
        self._id: str | None = None
        self.show_notice = False
        self.active = False
        try:
            if off or off_reason() is not None:
                return
            config = _read_config()
            if not config.get(_NOTICE_KEYS[interface]):
                self.show_notice = True
                return
            self._id = anonymous_id()
            if self._id is None:
                self._id = str(uuid.uuid4())
                _write_config({**config, "anonymous_id": self._id})
            self.active = True
        except Exception:  # Telemetry must never break a command.
            self.active = False

    def notice(self) -> str | None:
        """The notice, the first time only: what will be collected from the next run on. This run sends nothing."""
        if not self.show_notice:
            return None
        self.show_notice = False
        try:
            if off_reason() is not None:  # Turned off since the MCP server started.
                return None
            _write_config({**_read_config(), _NOTICE_KEYS[self.interface]: True})
        except Exception:
            pass  # Not saved, so the next run gives the notice again and still sends nothing.
        return MCP_NOTICE if self.interface == "mcp" else NOTICE

    def capture(self, event: str, properties: dict) -> None:
        if not self.active:
            return
        try:
            if off_reason() is not None:  # An MCP server can outlive `spakona telemetry disable`.
                self.active = False
                return
            payload = {
                "event": event, "uuid": _uuid7(), "distinct_id": self._id, "timestamp": _now(),
                "options": {"process_person_profile": False},
                "properties": {
                    "spakona_version": __version__, "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
                    "os": sys.platform, "arch": platform.machine(), "interface": self.interface,
                    "$geoip_disable": True, **properties},
            }
            if _env_on("SPAKONA_TELEMETRY_DEBUG"):
                print("telemetry (not sent): " + json.dumps(payload), file=sys.stderr)
                return
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="spakona-telemetry", daemon=True)
                self._worker.start()
            self._queue.put(payload)
        except Exception:
            pass

    def _run(self) -> None:
        while (event := self._queue.get()) is not None and not self._abandon:
            try:
                _post(event)
            except Exception:
                pass

    def close(self) -> None:
        """Wait briefly for queued events, then let the process exit with or without them."""
        worker, self._worker, self.active = self._worker, None, False
        if worker is not None:
            self._queue.put(None)
            worker.join(FLUSH_TIMEOUT)
            self._abandon = True


# --- event properties -------------------------------------------------------------------------------------

def error_type(exc: BaseException) -> str:
    """spakona's own error code (a fixed list) or the exception's class name. Never the message."""
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code) else type(exc).__name__


def client_label(value: object) -> str:
    """An MCP client's self-reported name or version, unless it isn't a plain short label."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}", value) else "other"
