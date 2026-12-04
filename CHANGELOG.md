# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project scaffolding: packaging, Apache-2.0 license, DCO contribution policy, Code of Conduct.
- CI on Python 3.11–3.15 (Linux, macOS, Windows), and a release workflow publishing to PyPI
  with Trusted Publishing and PEP 740 attestations.
- Security policy.
- Core data model: `Dimension`, `Rule`, `Ref`, `SourceLocation` and `Schema`, all immutable.
- `parse_schema()`, which validates a configuration document and reports every problem in one
  `SchemaError`, each with its location (e.g. `keys.db.user[2].when.env`).
- `{ ref: "scheme:path" }` values become `Ref` objects; `{ literal: ... }` wraps a value that
  would otherwise be read as a reference.
- The error hierarchy: `GraticuleError` and its subclasses from DESIGN.md §10, including
  `RefError` for malformed references.
- `Rule` and `Schema` support pickling and `copy.deepcopy`.
- `Graticule`, the resolution engine: `Graticule.from_dict(data, ambient=...)` (or
  `Graticule(schema, ambient=...)`), `resolve(key, **declared)` selecting the most specific rule,
  `bind(**declared)` views, and the `dimensions`, `keys` and `fixed` properties. `ambient=None`
  gives an unbound engine. `resolve()` returns a deep copy of list and mapping values.
- `RebindError`, raised when a bound view is asked to set a dimension it already fixed.
- `UndefinedError` and `AmbiguityError` carry the `key` and `cell`; `AmbiguityError` also carries
  the competing `rules` and its message suggests the `when` of a rule that would decide them.
- The engine deep-copies values when it is built, so changing the document passed to
  `from_dict` (or the values in a hand-built `Schema`) no longer changes the engine. Values that
  `copy.deepcopy` cannot handle, such as `MappingProxyType`, are copied structurally.
- `Graticule(schema)` checks a hand-built `Schema` and raises `SchemaError` listing every problem.
- Engines and bound views support `copy`, `copy.deepcopy` (both return the engine) and pickling.
- `DECISIONS.md`, a log of design decisions and the reasons for them.
