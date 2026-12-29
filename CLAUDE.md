# CLAUDE.md

Guidance for working on Graticule. Graticule picks exactly one configuration value for a key from
declarative rules over a finite, N-dimensional space. The project is pre-alpha: the package is still
scaffolding, and **[DESIGN.md](DESIGN.md) is the spec**. Read the relevant sections before you
implement anything, and keep the code and DESIGN.md in agreement. If an implementation needs to differ
from the design, update DESIGN.md in the same change and say why.

[DECISIONS.md](DECISIONS.md) records why things are the way they are. Check it before reversing a
choice, and add an entry (never rewrite an old one) when a change settles something the spec left open.

## Commands

The project uses uv for environments and tox for the version matrix. Run everything through `uv run`.

```sh
uv sync                                         # set up .venv with all dev tools
uv run pytest                                   # tests on the default Python
uv run pytest tests/test_x.py::test_name        # a single test
uv run tox                                      # every Python version (3.11–3.15) + lint + type
uv run tox -e lint                              # ruff format --check + ruff check
uv run tox -e type                              # mypy --strict over src and tests
uv run ruff format . && uv run ruff check --fix .
```

Before calling a change done, run `uv run tox -e lint,type` and `uv run pytest` at minimum.

## Design invariants (do not erode these)

- **The only precedence is specificity.** Rule A beats rule B only when A's `when` is a strict
  superset of B's. Do not add weights, dimension ordering, or "last rule wins."
- **Ambiguity is an error.** If more than one maximal rule matches, raise `AmbiguityError`, even when
  the values are equal (see §12.1). Never pick one silently.
- **No silent defaults for coordinates.** A missing declared dimension raises `IncompleteQueryError`,
  and setting an ambient dimension at lookup raises `AmbientOverrideError`.
- **Selection and dereferencing are separate steps.** `check()` and `explain()` never call
  `Resolver.resolve()`, and the core never needs credentials.
- **Selection, not composition.** No merging of values across rules and no interpolation between keys.
- **Report every problem at once.** Load-time validation collects all problems into one `SchemaError`
  and does not stop at the first.
- **Engines are immutable** after load and safe to share across threads.
- Every error derives from `GraticuleError` and uses the names in DESIGN.md §10.
- The features in §11 (set conditions, grouping, async, typed keys, multiple files) are out of scope
  for v1. Do not implement them unasked, but avoid design choices that would rule them out.

## Code conventions

- **The core has no runtime dependencies.** `dependencies = []` in pyproject.toml is deliberate.
  YAML support belongs behind the `yaml` extra and must be imported lazily, so that
  `import graticule` works without PyYAML installed.
- Python 3.11 is the oldest supported version, so use no syntax or stdlib API added after 3.11.
- Everything is typed and passes `mypy --strict`, tests included. The package ships `py.typed`.
- Ruff sets the line length (100) and the lint rule set. Markdown files are excluded from ruff, so
  keep any code samples in the docs aligned by hand.
- The project does not use Sphinx, so don't format comments for it: write plain `#` comments,
  not `#:` markers.
- The package uses the src layout (`src/graticule/`), and tests go in `tests/`.
- Every behavior change needs tests. Static checking means "whole space, brute force", so tests
  should cover gaps, ambiguities, and dead rules over small explicit spaces.

## Versioning and packaging

- hatch-vcs takes the version from git tags. **Never hard-code a version number.** `__version__`
  comes from `importlib.metadata`.
- CI runs `uv run --locked`, so after changing dependencies in pyproject.toml, run `uv lock` and
  commit `uv.lock`.
- Releases are cut by tagging. See RELEASING.md. Do not tag or publish unless asked.

## Commits, PRs, and the changelog

- **Every commit must be signed off: `git commit -s`.** A DCO check enforces it. To fix a branch
  that is missing sign-offs, run `git rebase --signoff main`.
- Work on a branch and open a PR. Do not commit directly to `main`.
- Add user-visible changes to `CHANGELOG.md` under `## [Unreleased]` in Keep a Changelog format.
- The public contact and copyright identity is Michael Austin <weetster.sec@gmail.com>, which is
  also the identity used in pyproject.toml.

## GitHub Actions workflows

- Pin every third-party action to a full commit SHA and add a `# vX.Y.Z` comment.
- Set `permissions: {}` at the workflow level and grant the minimum permissions per job. Use
  `persist-credentials: false` on checkout.
- CI runs zizmor on the workflows, so new workflow code must pass it (`uvx zizmor .`).
- `ci-ok` is the single required status. When you add a job, add it to that job's `needs`.
- Releases use PyPI Trusted Publishing. Never add API tokens or secrets for publishing.
