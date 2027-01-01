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
- `Graticule`, the resolution engine. Build one with `Graticule.from_dict()` (optionally fixing
  ambient dimensions), look values up with `resolve()`, which picks the most specific matching
  rule, and narrow it with `bind()`. Engines are immutable and safe to share.
- Clear errors when a lookup fails: `UndefinedError` for a gap, `AmbiguityError` when rules tie
  (with a suggestion for a rule that would settle it), and `RebindError` when a bound view is
  asked to change a dimension it already fixed.
- `DECISIONS.md`, a log of design decisions and the reasons for them.
- `Graticule.load()`, which reads a YAML file or stream (with the `graticule[yaml]` extra) using
  PyYAML's safe loader. Each rule records the file and line it came from, and every validation
  problem names its line. A key repeated within a YAML mapping is reported as an error instead
  of the last one silently winning. YAML merge keys (`<<`) are rejected.
- `graticule.ambient_from_env()`, which reads ambient dimension values from environment
  variables and names every one that is unset.
- Resolvers. Register them with `resolvers=[...]` on `Graticule.load()`, `Graticule.from_dict()`
  or `Graticule(schema)`, and `resolve()` dereferences a selected `Ref` through the resolver for
  its scheme, passing it the full query. The `Resolver` protocol and the `Query` type are exported.
- `Secret`, which wraps results from sensitive resolvers (the default) and masks them in `repr`,
  `str` and formatting; `reveal()` returns the value. A `Secret` is true when its value is.
- `ResolverError` (chained to the resolver's exception, never quoting a value),
  `UnknownSchemeError` for a reference with no resolver, and `DuplicateSchemeError` when two
  resolvers claim the same scheme.
- `Graticule.explain()`, which shows why a lookup selects what it does: the winning rule, the
  rules it beat, and each rule that does not match with the dimensions that exclude it, with
  file and line when the rules came from a file. Ambiguous and undefined cells are explained
  instead of raised, and references are shown as written, never resolved. It returns an
  immutable `Explanation` (with `Outcome`, `BeatenRule` and `UnmatchedRule`), whose `str()` is
  an aligned text report.
- `Graticule.check()`, which checks every key at every cell in scope by brute force and returns
  a `CheckReport` of gaps, ambiguities, dead rules (warnings: rules selected nowhere in the
  space), references with no resolver, and references a resolver's `validate()` rejects. It checks the whole space on an unbound engine,
  only the ambient and bound cells on a bound one, and accepts a slice such as
  `check(env="production")`. It never calls a resolver's `resolve()`, so it needs no credentials.
