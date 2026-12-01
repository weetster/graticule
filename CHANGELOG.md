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
