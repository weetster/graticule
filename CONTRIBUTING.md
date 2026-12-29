# Contributing to Graticule

Thanks for your interest in improving Graticule. This document covers the legal terms for
contributions and how to set up a development environment.

Everyone participating in the project is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Legal terms

### License of contributions

Graticule is licensed under the [Apache License, Version 2.0](LICENSE). As stated in section 5 of that
license, any contribution you submit is licensed under the same terms ("inbound = outbound"). You keep
the copyright in your contribution; there is no copyright assignment and no CLA.

### Developer Certificate of Origin (DCO)

Every commit must be signed off to certify that you have the right to submit it under the project's
license, as described in the [Developer Certificate of Origin](DCO). The sign-off is a line at the end
of the commit message:

```
Signed-off-by: Your Name <you@example.com>
```

Git adds it for you with `-s`:

```sh
git commit -s -m "Explain ambiguous cells in check reports"
```

The name and email must match the commit author. A check on every pull request verifies the
sign-off.

**If you write code as part of your job**, your employer may own it. Make sure you are permitted to
contribute it under the Apache License 2.0 before signing off — that is exactly what the sign-off
certifies.

**Forgot to sign off?** Fix the most recent commit with `git commit --amend -s --no-edit`, or every
commit on your branch with `git rebase --signoff main`, then `git push --force-with-lease`.

## Development setup

Graticule uses [uv](https://docs.astral.sh/uv/) for environments and [tox](https://tox.wiki/) to test
across Python versions.

```sh
git clone https://github.com/weetster/graticule.git
cd graticule
uv sync            # creates .venv with the package and all dev tools
```

### Running checks

```sh
uv run pytest                  # tests on your default Python
uv run tox                     # tests on every supported Python, plus lint and type checks
uv run tox -e 3.13             # one Python version
uv run tox -e lint             # ruff format check + lint
uv run tox -e type             # mypy
```

tox uses uv to create its environments, so missing Python versions can be installed with
`uv python install 3.11 3.12 3.13 3.14 3.15`. Versions that are not installed are skipped locally;
CI runs all of them. Every environment installs the versions pinned in `uv.lock`, so after
changing dependencies in `pyproject.toml`, run `uv lock` and commit the result.

To auto-format and fix lint issues: `uv run ruff format . && uv run ruff check --fix .`

## Pull requests

- Open an issue first for anything beyond a small fix, so we can agree on the approach. Graticule's
  scope is deliberately narrow (see the goals and non-goals in [DESIGN.md](DESIGN.md)).
- Keep changes focused, and include tests for behavior changes.
- Make sure `uv run tox` passes.
- Add an entry to [CHANGELOG.md](CHANGELOG.md) under "Unreleased" for user-visible changes.

## Reporting security issues

Please do not report security vulnerabilities in public issues. See [SECURITY.md](SECURITY.md).

## Releases

Maintainers: see [RELEASING.md](RELEASING.md).
