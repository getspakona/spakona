# Contributing

Thanks for wanting to help. spakona doesn't merge pull requests from outside the project, but it does take ideas, bug reports and code you write as a reference.

## How to contribute

- **Bugs:** open an issue with the command you ran, what you expected, what happened, and the spakona version (`pip show spakona`). A small repository or OpenAPI pair that reproduces it is the most useful thing you can send.
- **False positives and missed changes:** these matter most. Include the two OpenAPI documents (or the relevant excerpt), the call site, and what the right answer was. Each one can become a labelled test case.
- **New SDK mappings or rules:** open an issue first. Describe the provider-owned evidence (spec metadata, published docs) the mapping would rely on.
- **Code:** you're welcome to attach a patch or link a branch to an issue as a reference. If we take the change, a maintainer re-implements it in the project and credits you in [CHANGELOG.md](CHANGELOG.md).

By sending a patch or code in an issue, you agree it may be used, changed and distributed as part of spakona under its licence ([Elastic License 2.0](LICENSE)).

## Ground rules for changes

- No new runtime dependencies without a strong reason. spakona installs with `pip` and needs only PyYAML.
- Every new rule or mapping needs positive and negative test cases. The aim is fewer, more trustworthy findings.
- When spakona can't tell, it says so (`unknown`, `unresolved`). It never treats "not found" as "safe".

## Running the tests

```bash
python3 -m pip install -e .
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

Tests never send telemetry: `tests/helpers.py` turns it off. When you run a source build by hand, set `SPAKONA_NO_TELEMETRY=1`.

A new telemetry event or property needs an entry in `ALLOWED` in `tests/test_telemetry.py` and on https://spakona.dev/telemetry.

## Security issues

Don't open a public issue. See [SECURITY.md](SECURITY.md).
