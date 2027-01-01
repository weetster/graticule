# Graticule — Design

> Configuration resolved by coordinates.

Status: draft · Last updated: 2026-12-08

## 1. Problem

Most configuration libraries (Dynaconf, pydantic-settings, Hydra, Django settings) model variation along
one axis — usually "environment" — plus a linear stack of sources where later layers override earlier
ones. Real systems vary along several independent axes at once:

- **env**: staging, production
- **site**: on-premises, cloud
- **connection**: through a pooler, direct
- **component**: worker, manager, migrator

A value such as a database hostname or username can depend on any combination of these. With linear
layering there is no way to say "pooler connections in the cloud use this host" once and have it apply
across every environment and component. Teams end up with one of:

- Combinatorial key names (`PROD_CLOUD_POOLER_HOST`) and heavy duplication.
- Application code full of nested `if`/`else` that computes the value. There is always exactly one
  correct answer, but the logic is hard to read, hard to audit, and encodes precedence implicitly
  through statement order.

Graticule replaces that logic with declarative rules over a finite, N-dimensional space, and makes the
precedence explicit, checkable, and explainable.

## 2. Goals and non-goals

### Goals

1. **Selection by coordinates.** The caller states where it is and what it wants; the library selects
   exactly one value for a key.
2. **No implicit precedence.** No numeric weights, no dimension ordering, no "last file wins." The only
   precedence is specificity (§5).
3. **Ambiguity is an error.** If two rules could both apply and neither is more specific, the author
   must resolve it explicitly.
4. **Exhaustive static checking.** Because dimensions are finite, the whole space can be verified in CI:
   no gaps, no ambiguities, no dead rules.
5. **Traceability.** For any key and query, explain which rule won and why every other rule lost.
6. **Secrets stay out of the engine.** Values may be references resolved by pluggable, user-supplied
   resolvers after selection.
7. **Small, dependency-free core.** Pure Python ≥ 3.11. File formats and resolvers are adapters.

### Non-goals (v1)

- **Composition.** A value is selected, never assembled from parts of several rules. (No string
  interpolation across keys, no deep-merging of dicts.)
- **Source layering.** Graticule does not read environment variables, files, or remote stores by itself
  beyond optional loaders. It is not a Dynaconf replacement for general settings.
- **Integration with Dynaconf or any other config library.** Graticule is fully independent.
- **Secret management.** Graticule defines the resolver interface; it ships no vault clients in core.
- **Unbounded dimensions.** Every dimension has a declared, finite set of values.

## 3. Concepts

| Term | Meaning |
|---|---|
| **Dimension** | A named axis with a finite set of values, e.g. `env ∈ {staging, production}`. |
| **Space** | The Cartesian product of all dimensions. Each point is a **cell**. |
| **Key** | A named setting, e.g. `db.host`. Each key has its own independent rule set. |
| **Rule** | `(key, when, value)`. `when` is a partial assignment of dimensions to values. |
| **Query** | A full assignment: one value for every dimension. Identifies exactly one cell. |
| **Ambient dimension** | A fact about the running process (e.g. `env`, `site`), bound once at startup. |
| **Declared dimension** | Chosen by the caller per lookup (e.g. `component`, `connection`). |
| **Reference** | A value that names something to fetch later, e.g. `vault:secret/db#password`. |
| **Resolver** | User-supplied code that turns a reference into a real value. |

A rule **matches** a query when every condition in its `when` equals the query's value for that
dimension. A rule with an empty `when` matches every query — it is the key's default.

## 4. Configuration format

The core operates on plain Python data structures; file formats are loaders. YAML is the primary
format in examples (TOML handles lists of tables awkwardly; JSON lacks comments).

```yaml
dimensions:
  env:        { values: [staging, production], ambient: true }
  site:       { values: [onprem, cloud],       ambient: true }
  connection: { values: [pooler, direct] }
  component:  { values: [worker, manager, migrator] }

keys:
  db.user:
    - when: {}
      value: app_ro
    - when: { component: manager }
      value: app_rw
    - when: { component: migrator, env: production }
      value: app_owner
    - when: { component: migrator, env: staging }
      value: app_owner_staging

  db.host:
    - when: { site: onprem }
      value: db01.corp
    - when: { site: cloud }
      value: db.cloud.internal
    - when: { site: cloud, connection: pooler }
      value: pgbouncer.cloud.internal

  db.password:
    - when: { component: worker }
      value: { ref: "vault:secret/data/db/app_ro#password" }
    - when: { component: manager }
      value: { ref: "vault:secret/data/db/app_rw#password" }
    - when: { component: migrator }
      value: { ref: "vault:secret/data/db/owner#password" }
```

### Load-time validation

Loading fails (with all problems reported at once, not just the first) if:

- A `when` names an unknown dimension or a value outside that dimension's set.
- Two rules for the same key have identical `when` clauses.
- A key has no rules. (A key that is undefined everywhere is almost always a mistake. Saying so
  deliberately belongs to the intentional-gaps question, §12.2.)
- A value is malformed (e.g. a `ref` mapping with extra keys).
- The document is structurally invalid: `dimensions` or `keys` missing or not a mapping, an unknown
  field (at the top level, in a dimension, or in a rule), a dimension with an empty or duplicated
  value list, a non-boolean `ambient`, a rule that is not a mapping, or a `when` that is not a mapping.

Further details:

- Every rule must state both `when` and `value`. A default rule says `when: {}` explicitly.
- Dimension values are non-empty strings (see §12.3).
- Each problem carries a readable location into the document, such as `keys.db.user[2].when.env`.
  A name that is empty, not a string, or contains characters other than letters, digits, `_`, `-`,
  and `.` is written in brackets so it cannot be confused with another, as in `keys['a b'][0]` or
  `dimensions[1]`.
- A problem is reported once. A `when` that mentions a dimension whose declaration is itself invalid
  is not reported again.

### Reading YAML files

`Graticule.load(source, ambient=...)` reads a YAML file, given as a path or an open stream, and then
validates it exactly as `from_dict` does. It needs PyYAML, which is the optional `graticule[yaml]`
extra. PyYAML is imported only when a file is loaded, so `import graticule` works without it; if it
is missing, `load` raises `ImportError` with the install command (see DECISIONS.md D19).

- Only PyYAML's safe loader is used. Tags that build Python objects are rejected.
- Every rule records where it was written (`graticule.yaml:23`, the line of its `- when:`), as
  `rule.source`, for `explain()` and error messages. The path is kept as it was given. A rule
  reached through a YAML alias (`- *rule`) reports the line where it is defined.
- Every validation problem also carries the file and line (`problem.source`), and problems are
  listed in line order. A problem with no line of its own, such as a missing field, is placed at
  the mapping that lacks it.
- A key repeated within one YAML mapping is an error. PyYAML would otherwise keep the last one
  silently, which is "last rule wins" (DECISIONS.md D20). Keys that are equal once read count as
  repeated even when written differently, such as `1` and `0x1`. Each repeat is reported once, at
  its own line, naming the line of the first.
- YAML merge keys (`<<: *anchor`) are an error. PyYAML decides fields set by several merged
  mappings by an order that is not stable, which would be precedence by accident (DECISIONS.md
  D24). Sharing fields between rules is meant to become a feature of Graticule itself (§11).
  Anchors and aliases without `<<` are fine.
- Invalid YAML, or a file holding more than one document, raises `SchemaError` with the line of
  the syntax error. A character that YAML does not allow, or nesting too deep to read, raises
  `SchemaError` without a line. A missing file raises the usual `OSError`.
- Loading takes time linear in the size of the file, however many aliases it uses.

Values are opaque: strings, numbers, booleans, null, lists, and mappings are returned as written. A
mapping whose only key is `ref` is a reference. Its value must be a string of the form `scheme:path`,
where the scheme follows URI scheme syntax (a letter, then letters, digits, `+`, `-`, or `.`) and the
path is non-empty. A mapping that has a `ref` key alongside others is an error. A malformed
reference raises `RefError` (which is also a `ValueError`) when built directly through `Ref`. To
express a literal mapping that happens to have a single `ref` key, wrap it:
`{ literal: { ref: ... } }`. A mapping whose only key is `literal` is unwrapped, and its contents are
returned untouched. `ref` and `literal` are recognized only at the top level of a value, never inside
lists or nested mappings.

Values keep the types they were written with; they are not frozen at load. Instead the engine owns
its values and never hands them out. It deep-copies every value when it is built, so later changes to
the caller's document cannot reach it, and `resolve()` returns a deep copy of a list or mapping value,
so a caller that modifies its result cannot affect other lookups or other threads (§10). A value that
`copy.deepcopy` cannot handle, such as a read-only `MappingProxyType`, is copied structurally: dicts,
lists, tuples and read-only mappings are rebuilt around copies of their contents, and any other
uncopyable object is shared as-is. See DECISIONS.md (D1, D2).

## 5. Resolution

Resolution for a key and a query:

1. **Collect** every rule for the key whose `when` matches the query.
2. **Reduce to maximal rules.** Rule A **dominates** rule B when `when(A)` is a strict superset of
   `when(B)` (as sets of `dimension = value` pairs). Discard every matching rule dominated by another
   matching rule.
3. **Decide:**
   - Zero matching rules → `UndefinedError` (a gap).
   - Exactly one maximal rule → that rule wins.
   - More than one maximal rule → `AmbiguityError`, naming the competing rules and the cell.
4. **Dereference.** If the winning value is a reference, pass it to the resolver for its scheme (§8).

Because all matching rules agree with the query, domination among them reduces to comparing which
dimensions they constrain. Specificity is therefore a **partial order**, not a score. This is the same
rule Bazel uses for `select()`: among multiple matches, one must be a specialization of all the others.

### Why not weights or dimension priority

Weighted or ordered precedence (CSS specificity scores, Hiera's hierarchy order, `if`/`else` order)
always produces *an* answer, which is exactly the problem: overlapping rules are silently decided by an
incidental ordering. Graticule treats an unresolved overlap as a mistake in the configuration and asks
the author to state the answer for the intersection:

```yaml
# These overlap at {env: production, site: cloud, connection: pooler}:
- when: { env: production, connection: pooler }
  value: a
- when: { site: cloud, connection: pooler }
  value: b
# Resolution: add a rule for the intersection, which dominates both.
- when: { env: production, site: cloud, connection: pooler }
  value: b
```

### Ambiguity with equal values

If two maximal rules carry the same value, the result is still reported as ambiguous. The values may
diverge later, and `explain()` could not honestly name a single winner. (Open question §12.1.)

## 6. Ambient and declared dimensions

Dimensions are marked `ambient: true` in the schema. Ambient values are supplied once, when the engine
is constructed; declared values are supplied per lookup.

```python
g = Graticule.load("graticule.yaml", ambient={"env": "production", "site": "cloud"})

g.resolve("db.host", component="worker", connection="pooler")
# -> "pgbouncer.cloud.internal"
```

Rules:

- Construction fails if any ambient dimension is missing (`IncompleteQueryError`) or extra, or a
  value is not in its dimension's set (`UnknownDimensionError`). Naming a declared dimension in
  `ambient` counts as extra. An empty mapping is not the same as `None`: it fails if the schema has
  any ambient dimensions.
- A lookup fails if it omits a declared dimension (`IncompleteQueryError`) — there is no silent default
  for a coordinate.
- A lookup fails if it tries to set an ambient dimension (`AmbientOverrideError`), even to the value
  it already has. A staging process cannot accidentally ask for production values.
- A lookup fails if it names an unknown dimension or a value outside a dimension's set
  (`UnknownDimensionError`).
- For tests and tooling, `Graticule.load(..., ambient=None)` produces an **unbound** engine where every
  dimension is declared. `check()` and `explain()` work on either.

Graticule does not decide where ambient values come from. A small helper maps environment variables:

```python
ambient = graticule.ambient_from_env({"env": "APP_ENV", "site": "APP_SITE"})
```

It returns a plain mapping for `ambient=`. If any of the variables is unset or empty, it raises
`IncompleteQueryError` naming all of them. Values are checked against the schema when the engine is
built. Pass `environ=` to read from a mapping other than `os.environ`, for example in tests.

### Binding

Components usually know their identity once. `bind()` returns a view with some declared dimensions
fixed:

```python
worker = g.bind(component="worker")
worker.resolve("db.user", connection="direct")   # -> "app_ro"
```

An engine can also be built from an already validated `Schema` with `Graticule(schema, ambient=...)`.
A hand-built schema is checked for the consistency that `from_dict` guarantees: every `when` names
known dimensions and values, no key repeats a `when` or has no rules, and every rule and dimension
sits under its own name. Problems are reported together in one `SchemaError`.

A bound view cannot rebind a dimension it already fixed, in either `bind()` or `resolve()`, even to
the same value. That raises `RebindError`; trying to bind an ambient dimension raises
`AmbientOverrideError`. On an unbound engine any dimension can be bound, ambient ones included. A view
shares its parent's rules and leaves the parent unchanged, and its `fixed` property shows every fixed
coordinate (ambient values first, in schema order).

`RebindError` is separate from `AmbientOverrideError` because the cause differs: one is the process's
own identity, the other a choice made earlier by the same code.

## 7. Static checking

Since every dimension is finite, the space can be checked by brute force: resolve every key at every
cell. For realistic sizes (tens to low thousands of cells × tens of keys) this is instantaneous, and
brute force is easier to trust than clever pairwise analysis.

```python
report = g.check()
report.ok               # bool: no errors (dead rules are only warnings)
report.scope            # the fixed coordinates: ambient, bound and the slice
report.gaps             # Gap(key, cell)                 no rule matches
report.ambiguities      # Ambiguity(key, cell, rules)    several maximal rules
report.dead_rules       # DeadRule(key, rule)            never wins or ties anywhere
report.unknown_schemes  # UnknownScheme(key, rule, scheme)  no resolver registered
report.invalid_refs     # InvalidRef(key, rule, error)   resolver.validate() rejected it
```

- On a bound engine, `check()` covers only the cells consistent with the ambient (and bound)
  values. On an unbound engine it covers the whole space. `check(env="production")` restricts to a
  slice; the slice is validated as `bind()` validates its arguments, so it cannot set an ambient or
  already bound dimension.
- `check()` never calls `Resolver.resolve()` and needs no credentials, so it runs in CI.
- Gaps, ambiguities and references are checked within the scope. Dead rules are not: a rule is
  **dead** when it is not maximal in any cell of the whole space, so deleting it would change no
  lookup, and every check reports the same dead rules. A default overridden for production is
  not dead on a production engine, since staging still selects it. A rule that only ties is not
  dead either; the tie is reported as an ambiguity.
- References are checked only in rules that can be selected somewhere in scope (maximal in at
  least one cell): each must have a registered resolver, and the resolver's `validate()`, if it
  has one, is called once per rule. `error` is the exception's type and message as text, e.g.
  `"ValueError: vault refs must be 'path#field'"`; an exception that is not an `Exception`
  propagates.
- Findings are immutable and ordered by key (document order), then by cell (schema order of
  dimensions and values) or by rule (document order). Their rules are copies, like an
  `Explanation`'s, and a rule in several findings is the same copy. `report.errors` and `report.warnings` list every error and every warning, and
  `str(report)` is a text report, one finding per line.
- Reports collapse repetitive results (e.g. a gap across every `component` value is reported once as a
  region, not once per cell).
- A CLI wraps it: `graticule check graticule.yaml` exits non-zero on failure.

Dead rules are warnings by default, since a rule kept for documentation is sometimes intentional.
Gaps and ambiguities are errors.

### Optional keys

By default a gap is an error. A key may declare that it is intentionally undefined in some region
(open question §12.2).

## 8. References and resolvers

Selection and dereferencing are separate steps. The engine selects a value; if it is a reference, the
resolver registered for its scheme fetches the real value.

```python
from typing import Any, Protocol

class Resolver(Protocol):
    scheme: str            # e.g. "vault"
    sensitive: bool        # optional, default True: results are wrapped in Secret

    def resolve(self, ref: Ref, query: Query) -> Any: ...
    def validate(self, ref: Ref) -> None: ...   # optional; static, no I/O; raise to reject
```

`sensitive` and `validate` are optional, which a `Protocol` cannot express, so the exported
`Resolver` type declares only `scheme` and `resolve`, and the engine reads the other two only if
they are present. All of a resolver's attributes are read once, when the engine is built, so
changing `sensitive` afterwards has no effect.

- **`Ref`** holds the scheme and the rest of the string (`vault:secret/data/db/app_rw#password` →
  scheme `vault`, path `secret/data/db/app_rw#password`). How the path is interpreted is entirely up to
  the resolver.
- **The query is passed to the resolver.** A resolver can choose a vault role or auth method from
  `component` and `env`, so a worker authenticates as a worker. The query is the full cell (ambient,
  bound and declared coordinates, in schema order) as a read-only mapping.
- **Schemes match exactly.** A reference's scheme is compared with each resolver's `scheme` as
  written, without case folding.
- **Only references are dereferenced.** Any other value, including one wrapped in `literal`, is
  returned without touching a resolver, so a configuration with no references needs no resolvers.
  A resolver is called on every lookup that selects a reference.
- **Caching, TTLs, leases, and rotation belong to the resolver.** Graticule may ship an optional
  `cached(resolver, ttl=...)` wrapper, but the core does not cache. Results are returned without
  copying, so a caching resolver should hand out copies of mutable results.
- **Errors** from a resolver (any `Exception`) are wrapped in `ResolverError`, chained to the
  original, which carries the key, the cell, the rule, and the reference (never the value). Its
  message names the original exception's type but not its message, which may quote fetched data.
  A selected reference whose scheme has no resolver raises `UnknownSchemeError` at lookup, naming
  the registered schemes; `check()` reports the same thing statically.

### Registration

Resolvers are registered explicitly, and only explicitly:

```python
g = Graticule.load("graticule.yaml", ambient=..., resolvers=[HvacResolver(client)])
```

`load`, `from_dict` and `Graticule(schema, ...)` all take `resolvers=`, and views made by `bind()`
share their parent's; `resolvers=None` means none. Two resolvers claiming the same scheme raise
`DuplicateSchemeError` when the engine is built, naming every such scheme. An object that is not a
resolver (no valid `scheme` string, no callable `resolve`, a non-bool `sensitive`, a non-callable
`validate`) raises `TypeError`, which lists every such object, and any duplicated scheme, at once.
Pickling an engine pickles its resolvers too. Graticule does not discover resolvers from
installed packages (no entry points): which resolver handles a scheme, and how it authenticates, is
always visible in the code that builds the engine. Third-party packages (e.g. `graticule-hvac`,
`graticule-aws-secrets`) export resolver classes for users to import; a `from_env()` constructor is
the suggested convention for a resolver that configures itself from the environment.

### Redaction

Values from sensitive resolvers are returned wrapped in `Secret`, whose `repr`/`str` (and
formatting) are masked as `**********`; `secret.reveal()` returns the underlying value. A resolver
that already returns a `Secret` is not wrapped twice. Secrets compare and hash by value, are true
when their value is, and are immutable; pickling one stores the value in the clear. Equality uses
the value's own `==`, which is not constant-time, so code that checks untrusted input against a
credential should use `hmac.compare_digest` on the revealed values. `explain()` and `check()` show references, never resolved values.

No message Graticule produces contains a resolved value, and none shows a resolver's `repr`, which
may hold credentials: resolvers are named by class. Graticule's own frames hold no resolved value
when an error is raised, so a traceback that captures locals shows none. A resolver's own frames
and `repr` are its responsibility: a `repr` must not show fetched data.

### Example resolver (user code, not part of graticule)

```python
import hvac

class HvacResolver:
    scheme = "vault"
    sensitive = True

    def __init__(self, client: hvac.Client):
        self.client = client

    def validate(self, ref):
        if "#" not in ref.path:
            raise ValueError("vault refs must be 'path#field'")

    def resolve(self, ref, query):
        path, field = ref.path.split("#", 1)
        data = self.client.secrets.kv.v2.read_secret_version(path=path.removeprefix("secret/data/"))
        return data["data"]["data"][field]
```

## 9. Explaining

```python
print(g.explain("db.host", component="worker", connection="pooler"))
```

```
db.host @ {env: production, site: cloud, connection: pooler, component: worker}
  = "pgbouncer.cloud.internal"

  WON      {site: cloud, connection: pooler}   graticule.yaml:23
  BEATEN   {site: cloud}                       graticule.yaml:21   (less specific than winner)
  NO MATCH {site: onprem}                      graticule.yaml:19   (site is cloud)
```

`explain()` returns a structured object (winner, beaten rules, non-matching rules with the excluding
dimension, source locations); the text above is its `__str__`. It validates the query exactly as
`resolve()` does, but an ambiguous or undefined cell is explained rather than raised. For an
ambiguous cell it lists every maximal rule as `TIED`, with its value, and suggests the `when` that
would decide them; a beaten rule then names the tied rules that dominate it. Rules appear grouped
(winner or tied, beaten, no match), in document order within each group, and the source column is
left out when no rule has a source (an engine built with `from_dict`). It never dereferences
references: a reference is shown as written, e.g. `= ref vault:secret/data/db/app_ro#password`.
A CLI form is `graticule explain graticule.yaml db.host env=production site=cloud ...`.

The structured object is an immutable `Explanation` with `key`, `cell`, `outcome` (an `Outcome`:
`won`, `ambiguous` or `undefined`), `winner` (or `None`), `maximal` (the winner, or every tied
rule), `beaten` (each a `BeatenRule` with the `rule` and the maximal rules `by` which it is
dominated) and `unmatched` (each an `UnmatchedRule` with the `rule` and the `dimensions` that
exclude it). Its rules are copies, like those an `AmbiguityError` carries. Building one directly
checks that its parts agree with each other and with the cell, and raises `ValueError` if not.
Values are shown in YAML flow style, as written (strings quoted, `true`, `null`, `.inf`, ISO
dates).

## 10. Python API sketch

```python
class Graticule:
    def __init__(self, schema, *, ambient=None, resolvers=()): ...
    @classmethod
    def load(cls, source, *, ambient=None, resolvers=()) -> "Graticule": ...
    @classmethod
    def from_dict(cls, data, *, ambient=None, resolvers=()) -> "Graticule": ...

    def resolve(self, key: str, /, **declared) -> Any: ...
    def bind(self, /, **declared) -> "Graticule": ...
    def explain(self, key: str, /, **declared) -> Explanation: ...
    def check(self, /, **slice) -> CheckReport: ...

    @property
    def dimensions(self) -> Mapping[str, Dimension]: ...
    @property
    def keys(self) -> Sequence[str]: ...
    @property
    def fixed(self) -> Mapping[str, str]: ...   # ambient and bound coordinates
```

`key` is positional-only so that a dimension may be named `key` (or `self`).

Errors all derive from `GraticuleError`:

- `SchemaError` (load-time validation; holds a list of problems, each with a location and, for a
  file, its line)
- `RefError` (a malformed reference; also a `ValueError`. Inside a document it is reported as a
  `SchemaError` problem)
- `UndefinedError`, `AmbiguityError` (resolution; both carry `key` and the full `cell`, and
  `AmbiguityError` carries the competing `rules` and suggests the `when` that would decide them)
- `IncompleteQueryError`, `UnknownDimensionError`, `AmbientOverrideError`, `RebindError` (bad queries,
  bindings, or ambient values)
- `UnknownKeyError`
- `ResolverError`, `UnknownSchemeError` (dereferencing; both carry `key`, `cell`, `rule` and `ref`)
- `DuplicateSchemeError` (two resolvers for one scheme; also a `ValueError`)

Engines are immutable after load and safe to share across threads. Values are held as written,
so the engine copies them at load and `resolve()` returns a deep copy of any mutable value (§4)
rather than the engine's own object; the rules an `AmbiguityError` carries are copies too.
`copy.copy()` and `copy.deepcopy()` of an engine or view return it unchanged, and pickling rebuilds
it (which needs its values to be picklable). Resolver thread safety is the resolver's responsibility.

## 11. Future extensions

These are deliberately out of v1, and the v1 design should not preclude them.

- **Set conditions.** `when: { env: [staging, production] }`. Each rule then covers a box (orthotope)
  in the space, and domination generalizes to strict box containment — still a per-dimension subset
  check. The partial order and the checker are unchanged in spirit.
- **Grouping as syntax.** One `when` block setting several keys, expanded at load time into one rule
  per key. Resolution and `explain()` stay per key. Typical use: a connection profile where host, port,
  and sslmode change together.
  ```yaml
  - when: { site: cloud, connection: pooler }
    set:
      db.host: pgbouncer.cloud.internal
      db.port: 6432
      db.sslmode: require
  ```
- **Shared fields between rules.** A first-class way for several rules to share fields, in place
  of YAML merge keys, which are rejected (§4). Its semantics would be Graticule's own and the
  same in every file format, with conflicts reported rather than decided by order. It may fall
  out of grouping and set conditions above, or need syntax of its own.
- **Async resolvers.** An `AsyncResolver` protocol and `await g.aresolve(...)`.
- **Typed keys.** Declare a key's type in the schema and validate every rule's value at load time.
- **Multiple files.** Splitting dimensions and keys across files, merged at load with duplicate
  detection. (Not layering: a duplicate `when` for the same key is still an error.)
- **Export.** Render the resolved values for one cell as environment variables or a flat file, for
  tools that cannot call Python.

## 12. Open questions

1. **Ambiguity with identical values.** Strict (current proposal) or allowed? Strict is simpler to
   explain and safer as values change; lenient reduces boilerplate.
2. **Intentional gaps.** How should a key say "undefined here"? Options: a key-level `defined_when`
   region, an explicit `value: !undefined` sentinel rule, or `required: false` plus `resolve(...,
   default=...)`. A sentinel rule keeps it inside the same specificity model, which is appealing.
3. **Dimension values beyond strings.** Are booleans or integers worth supporting, or are string
   enums enough?
4. **Should ambient-ness live in the schema?** It documents intent and lets `check()` reason about
   slices, but a dimension may be ambient in production and declared in a test harness. The unbound
   engine (§6) covers the test case; is that enough?
5. **Distribution name.** `graticule` appeared unclaimed on PyPI as of 2026-11-25; reserve it with a
   placeholder release.

## 13. Prior art

- **Puppet Hiera** and its Python ports (`hyera`, `phiera`, `piera`): context-keyed lookup, but
  precedence comes from the order of the hierarchy.
- **settingscascade** (Python): most-specific selector wins, using CSS-style specificity scores rather
  than a partial order; overlaps are decided, not reported.
- **Bazel `select()`**: the same strict-superset specialization rule Graticule uses, with ambiguity
  treated as an error.
- **CSS cascade**: specificity, but scored and ordered.
- **Feature-flag targeting** (LaunchDarkly and similar): rule-based selection over attributes, but
  ordered first-match rules and a runtime service.
- **CUE**: lattice-based unification of constraints; far more general, and composition rather than
  selection.
