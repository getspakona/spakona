"""Check built distributions: the package is complete and nothing private ships.

Usage: python scripts/check_dist.py dist
"""
import re
import sys
import tarfile
import zipfile
from pathlib import Path

WHEEL_REQUIRED = {"spakona/__init__.py", "spakona/cli.py", "spakona/core.py", "spakona/fetch.py", "spakona/mcp.py", "spakona/stripe_data.py", "spakona/stripe_sdk.py", "spakona/stripe_setup.py", "spakona/telemetry.py"}
LICENSE_FILES = ("LICENSE", "NOTICE")
# Names and contents that must never be in a public build.
FORBIDDEN_NAMES = re.compile(r"(^|/)(\.env(\..+)?|\.spakona|\.git|\.venv|[^/]+\.bundle|[^/]+\.pem|[^/]+\.key)(/|$)", re.IGNORECASE)
FORBIDDEN_TEXT = re.compile(rb"/Users/[A-Za-z]|/home/[a-z][a-z0-9_-]*/|sk_live_[0-9A-Za-z]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")


def members(path: Path) -> dict[str, bytes]:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    with tarfile.open(path) as archive:
        return {m.name.split("/", 1)[1]: archive.extractfile(m).read() for m in archive.getmembers() if m.isfile() and "/" in m.name}


def check(path: Path) -> list[str]:
    files = members(path)
    problems = [f"{path.name}: private path {name}" for name in files if FORBIDDEN_NAMES.search(name)]
    problems += [f"{path.name}: private text in {name}" for name, data in files.items() if FORBIDDEN_TEXT.search(data)]
    if path.suffix == ".whl":
        problems += [f"{path.name}: missing {name}" for name in sorted(WHEEL_REQUIRED - files.keys())]
        for license_file in LICENSE_FILES:
            if not any(name.endswith(f"licenses/{license_file}") for name in files):
                problems.append(f"{path.name}: missing {license_file}")
    else:
        problems += [f"{path.name}: missing {name}" for name in ("LICENSE", "NOTICE", "README.md", "tests/helpers.py", "tests/fixtures/THIRD_PARTY_NOTICES.md") if name not in files]
    return problems


def main(directory: str) -> int:
    builds = sorted(Path(directory).glob("*.whl")) + sorted(Path(directory).glob("*.tar.gz"))
    if len(builds) < 2:
        print(f"expected a wheel and an sdist in {directory}, found {[b.name for b in builds]}")
        return 1
    problems = [problem for build in builds for problem in check(build)]
    for problem in problems:
        print(problem)
    print(f"checked {len(builds)} distribution(s): {'FAILED' if problems else 'ok'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "dist"))
