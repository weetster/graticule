# Design decisions

A log of decisions made while building Graticule, with the reasons for them and the options that
were turned down. [DESIGN.md](DESIGN.md) is the spec and says *what* the library does; this file
records *why*, so a later change can tell a deliberate choice from an accident.

Add an entry when a change settles something the spec left open or goes against an obvious
alternative. Don't rewrite an old entry when a decision changes: add a new one that supersedes it,
and mark the old one "Superseded by Dn". Each entry names the issue or PR where it was made.

The core invariants (specificity is the only precedence, ambiguity is an error, no silent defaults,
selection rather than composition) are argued in DESIGN.md §2 and §5 and aren't repeated here.

## Values

### D1. Values are stored as written, not frozen; callers get copies

*Decided in #3 (PR #12). Extended by D2.*

Rule values keep the types the author wrote: a mapping stays a `dict` and a list stays a `list`.
The engine never hands out its own value objects: `resolve()` returns a deep copy of any list or
mapping value. Scalars and `Ref`s are immutable and are returned as-is.

Options considered:

- **A. Return the stored object.** No copying, and types are kept. But a caller that changes its
  result (`cfg["pool_size"] += 1`) changes it for every later lookup and every other thread. That is
  a hard bug to trace, and it breaks the promise that engines are immutable and safe to share.
- **B. Deep-copy and freeze at load** (lists become tuples, dicts become read-only mappings). True
  immutability with no copying at lookup. But callers get different types from what they wrote,
  which breaks `isinstance(v, dict)`, `json.dumps`, pydantic validation and code that expects a
  list. It also brings back pickling trouble, and freezing has to handle every type a YAML parser
  can produce (dates, custom tags).
- **C. Store as written and copy on the way out.** *Chosen.* Callers get the types they wrote and
  nothing they do can change the engine. Each lookup of a list or mapping value pays for a copy,
  which is small for configuration-sized values.

### D2. The engine also copies values when it is built

*Decided in the review of #4 (PR #13).*

D1 only covered what callers do with results. The review found that an engine still shared the
value objects in the document passed to `from_dict` (or in a hand-built `Schema`), so a caller
that kept and later edited that document changed the engine. The engine now deep-copies every value
once when it is built. This is a plain copy, not a freeze, so D1's reasons for rejecting option B
still hold and types are unchanged.

Some values can't be deep-copied: `copy.deepcopy` raises `TypeError` on a `MappingProxyType`, for
instance. Rather than fail, or convert such values to plain dicts (which would change their type,
against D1), the engine copies them structurally: dicts, lists, tuples and read-only mappings are
rebuilt around copies of their contents, and any other uncopyable object is shared as-is. The
rules attached to an `AmbiguityError` are copies too, so an error can't leak the engine's values.

### D3. `ref` and `literal` are recognized only at the top level of a value

*Decided in #3 (PR #12).*

A value is a reference only if the whole value is a mapping whose single key is `ref`. Nested
mappings are plain data, so an arbitrary data structure never needs escaping below the top level.
A `ref` mapping with other keys is an error, because it is almost certainly a mistake. A
`{literal: ..., other: ...}` mapping is passed through as data, because only a mapping whose single
key is `literal` is a wrapper.

### D4. Reference syntax and `RefError`

*Decided in #3 (PR #12).*

A reference scheme follows URI scheme syntax (a letter, then letters, digits, `+`, `-` or `.`), and
the path must not be empty. The path is opaque and belongs to the resolver. A malformed reference
raises `RefError`, which is both a `GraticuleError` and a `ValueError`, because building a `Ref`
directly with a bad argument is an ordinary value error. Inside a document it is reported as one
problem in the `SchemaError`.

## Schema and validation

### D5. Every rule states `when`; a default rule says `when: {}`

*Decided in #3 (PR #12).*

Leaving `when` out could mean "always" or could be a typo, and the design allows no silent defaults.
Writing `when: {}` makes a default rule visible.

### D6. Unknown fields are errors

*Decided in #3 (PR #12).*

An unknown field at the top level, in a dimension or in a rule is reported rather than ignored. A
stray `weight:` or `priority:` on a rule would otherwise look like it does something. This leaves
room for the `set:` grouping syntax (DESIGN.md §11), which would be added as a known field.

### D7. Dimension values are non-empty strings

*Decided in #3 (PR #12), pending DESIGN.md §12.3.*

Until the open question on non-string values is settled, values must be strings. A YAML `yes`,
`true` or number in a `when` gets an error that suggests quoting it, rather than "True is not a
value of dimension ...". Loosening this later breaks nobody; tightening it would.

### D8. A key with no rules is a load error

*Decided in #3 (PR #12).*

`keys: {db.port: []}` is almost always a half-finished edit or a merge that lost the rules. As an
error it is caught at load with an exact location, instead of surfacing later as a gap across the
whole space, and at runtime as `UndefinedError` where a missing key would give `UnknownKeyError`.
Saying "undefined here" on purpose belongs to the intentional-gaps question (DESIGN.md §12.2), and
an empty list is not how to say it. As with D7, an error can be relaxed later without breaking
anyone.

### D9. Each problem is reported once, at a location that can be read only one way

*Decided in #3 (PR #12).*

A `when` that names a dimension whose own declaration is broken doesn't add a second "unknown
dimension" problem. Locations such as `keys.db.user[2].when.env` write unusual names in brackets as
Python literals (`keys['']`, `keys['a.b[0]']`, `dimensions[1]`), so an empty name, the integer `1`
and the string `"1"`, or a name containing dots can't be confused with each other.

### D10. `Graticule(schema)` checks a hand-built schema

*Decided in the review of #4 (PR #13).*

`Graticule` can be built from a `Schema` directly, skipping `parse_schema`. The model types check
their own fields but not how they fit together, so a hand-built schema could name an unknown
dimension in a `when`, which crashed `resolve()` with a bare `KeyError` and broke the rule that
every error derives from `GraticuleError`. The constructor now runs `check_schema()`, which reports
unknown dimensions and values, duplicate `when`s, keys with no rules, and rules or dimensions filed
under the wrong name, all in one `SchemaError`. The check is cheap, so it also runs on schemas from
`parse_schema`, which always pass.

## Resolution and the engine

### D11. Equal values still count as ambiguous

*From DESIGN.md §5; still open as §12.1.*

Two maximal rules with the same value raise `AmbiguityError`. The values may diverge later, and
`explain()` couldn't name a single winner. Strict is simpler to explain and can be relaxed later
if it proves too noisy.

### D12. Rebinding a fixed dimension raises a new `RebindError`

*Decided in #4 (PR #13).*

The design said a bound view can't rebind a dimension but named no error. `RebindError` is raised
in both `bind()` and `resolve()`, even for the same value. It is separate from
`AmbientOverrideError` because the cause differs: an ambient value is the process's identity, while
a bound value is a choice the same code made earlier.

### D13. Errors for bad ambient values reuse existing errors

*Decided in #4 (PR #13).*

A missing ambient dimension raises `IncompleteQueryError`. An unknown dimension, a declared
dimension passed as ambient, or a value outside a dimension's set raises `UnknownDimensionError`.
`ambient={}` is not the same as `ambient=None`: it fails if the schema has ambient dimensions, so an
engine can't become unbound by accident.

### D14. Resolution errors carry structured details

*Decided in #4 (PR #13).*

`UndefinedError` and `AmbiguityError` carry `key` and the full `cell`, and `AmbiguityError` carries
the competing `rules`. Its message suggests the `when` of a rule that would decide them. Tools such
as `check()` and `explain()` can use the details without parsing messages.

### D15. Small API choices

*Decided in #4 (PR #13).*

- `resolve(key, /, **declared)` and `bind(/, **declared)` take their non-dimension arguments by
  position only, so a dimension may be named `key` or `self`.
- A `fixed` property shows a view's ambient and bound coordinates.
- `Graticule(schema, ambient=...)` is a public constructor alongside `from_dict` (see D10).

### D16. Engines copy as themselves and pickle by rebuilding

*Decided in #3 (PR #12) for `Rule` and `Schema`, and in the review of #4 (PR #13) for engines.*

`Rule` and `Schema` support pickling and `copy.deepcopy`, rebuilding their read-only mappings, so
applications can copy or cache objects that hold them. An engine originally failed both, because
its `__setattr__` always raises. Now `copy.copy()` and `copy.deepcopy()` return the engine itself,
which is correct for an immutable object, and pickling rebuilds it from its schema, ambient values
and bound dimensions. Calling `__init__` a second time on a built engine raises `AttributeError`, so
an engine shared across threads can't be changed in place. `bind()` returns an instance of the
engine's own class, so subclasses keep their type.

## Loading files

### D19. A missing PyYAML raises `ImportError`, not a `GraticuleError`

*Decided in #5.*

CLAUDE.md asks every error to derive from `GraticuleError`, but a missing optional dependency is a
broken installation, not a bad configuration. Code that catches `GraticuleError` around loading to
report a configuration mistake shouldn't treat a deployment fault as one. `ImportError` is what
Python code conventionally raises for a missing optional dependency, and its message gives the
install command (`pip install 'graticule[yaml]'`). For the same reason a missing or unreadable file
raises the usual `OSError`. Invalid YAML is a configuration mistake, so it raises `SchemaError`
with the line of the syntax error.

### D20. A repeated key in a YAML mapping is an error

*Decided in #5.*

PyYAML keeps the last of two equal keys in a mapping and drops the first without a word. For
Graticule that would be "last rule wins": a second `db.host:` block would silently replace the
first, and a rule with two `value:` lines would pick the second. The loader reports every repeated
key as a `SchemaError` problem at its line, together with any validation problems. Merge keys
(`<<: *anchor`) are allowed, since overriding merged fields is what they are for.

### D21. PyYAML is a test dependency, so the YAML tests always run

*Decided in #5.*

The issue asked for the YAML tests either to skip cleanly without PyYAML or to be required in CI.
They are required: PyYAML is in the `test` dependency group, so `uv run pytest`, every tox
environment and CI always run them, and a missing dependency can't make them pass by skipping.
Working without PyYAML is still tested, by hiding the module: `import graticule` and `from_dict`
run in a subprocess where `import yaml` fails, and `Graticule.load` is checked to raise the
`ImportError` that names the extra. mypy uses the `types-pyyaml` stubs.

### D22. Source lines come from a walk over PyYAML's node tree

*Decided in #5. Superseded by D23.*

The loader composes the YAML node tree with the safe loader, walks it to record the line of every
location (spelled the way validation spells them, such as `keys.db.user[2].when.env`), and then
builds plain data from the same tree. `parse_schema` takes a `locate` callback that turns a
location into a `SourceLocation`, which it attaches to rules and problems. Validation itself stays
format-agnostic, and a later loader (for TOML or JSON) only has to supply its own `locate`.
Turned down: a custom constructor that returns mapping and string subclasses carrying their marks.
Those subclasses would leak into rule values, against D1.

### D23. Source lines come from a side table filled by PyYAML's own constructors

*Decided in the review of #5 (PR #14). Supersedes D22. Merge keys and the reason `id()` keys are
safe are revised by D24.*

The review of PR #14 found that D22's separate walk over the node tree, matched to problems by
location strings, caused several bugs:

- **Exponential cost.** The walk expanded every alias, so a small "billion laughs" file
  effectively hung. `yaml.safe_load` builds the same file in milliseconds.
- **Quadratic cost.** Each lookup scanned every recorded location.
- **Wrong lines for dotted names.** Prefix matching on strings confused sibling keys such as `db`
  and `db.host`.
- **Repeated reports.** A repeated key inside an anchored mapping was reported once per alias.
- **Different data.** An unquoted `=` key loaded differently from `yaml.safe_load`.
- **Escaping errors.** Invalid bytes escaped as PyYAML's `ReaderError`, because the loader was
  created outside the error handling.

Options considered:

- **A. Patch the walk.** Memoise it per node, and index locations as a tree instead of strings.
  This fixes the bugs but keeps a second traversal that has to mirror PyYAML's construction:
  merge keys, `=` keys and aliases.
- **B. ruamel.yaml's round-trip loader.** It records positions (`.lc.line`, `.lc.key()`) and
  rejects duplicate keys by default, with no custom loader code. Turned down: it is a much heavier
  dependency with a history of API churn. Its `CommentedMap` and `CommentedSeq` types would leak
  into rule values unless converted back to plain data (D1).
- **C. A `SafeLoader` subclass whose map and seq constructors record lines.** *Chosen.* PyYAML
  builds the document itself, so the data is exactly what `yaml.safe_load` returns, and each
  mapping and list is built once however many aliases point at it. The constructors record
  `id(container) -> line` and `(id(container), key or index) -> line` in a side table. Lookup is
  one dict access.

`parse_schema`'s `locate` hook now takes the container and the key in question, not a location
string: `locate(container)` or `locate(container, key)`. The validator already holds both when it
reports a problem.

Registering constructors with `add_constructor` on a subclass is PyYAML's documented extension
point, and `construct_mapping` and `construct_sequence` are used as its documentation shows. One
detail is borrowed from PyYAML's internals: the constructors yield the empty container before
filling it, as `SafeConstructor` does, so recursive aliases still work. A test checks that the
loaded data equals `yaml.safe_load`'s output, to catch a PyYAML change that breaks this. Keying by
`id()` is safe because the loaded document stays alive while it is validated.

Consequences, also in DESIGN.md §4:

- **Aliased rules.** A rule reached through an alias (`- *rule`) reports the line where it is
  defined, since it is the same object.
- **Repeated keys.** Each one is reported once, at its own line and under the first path that
  reaches its mapping.
- **Merge keys.** Several sources merged into one mapping (`<<: [*a, *b]`) that set the same
  field are decided by PyYAML's merge order, not reported. A mapping's own keys still override
  merged ones, which is the point of merging. Rejecting conflicting merges would mean
  reimplementing PyYAML's merge handling, so merges are left as YAML defines them. Authors who
  want no precedence at all should not merge rules.
- **Bad bytes.** A character not allowed in YAML gives a `SchemaError` without a line, because
  PyYAML reports only a character position.

### D24. YAML merge keys are rejected, and YAML-level checks run while composing

*Decided in the second review of #5 (PR #14). Revises D20 and D23 on merge keys.*

D20 and D23 allowed merge keys (`<<: *anchor`), leaving fields set by several merged mappings to
"PyYAML's merge order". The second review showed there is no such order to rely on. PyYAML 6.0.4
removes repeated merged keys by the identity of the key strings, so whether two merged mappings
share a key object, which depends on CPython's string caching, decides which value wins. In the
review's example, two fields merged from the same two mappings had opposite winners. That is "last
rule wins" picked by accident, against DESIGN.md §2 and §5. Merges were also behind every bug in
both reviews:

- **A false repeat.** Merging a mapping that itself merges changed the inner mapping before it
  was checked, so a valid file reported a repeated key.
- **Missed repeats.** A repeated key inside a mapping used only through `<<` was never checked.

Options considered:

- **A. Keep merges and report a field set by more than one merged mapping**, unless the mapping
  sets it itself. This fixes the accident, but Graticule would still depend on YAML's merge
  semantics, which YAML 1.2 dropped. Other file formats would have no equivalent.
- **B. Reject merge keys.** *Chosen.* Sharing fields between rules should be a feature of
  Graticule, defined the same way for every file format, not a quirk of one parser. It is listed
  as a future extension in DESIGN.md §11. Anchors and aliases without `<<` are unaffected: an
  alias is the same value, not a combination.

How the loader changed:

- **Checks while composing.** Repeated keys and merge keys are found in `compose_mapping_node`,
  once per mapping, before PyYAML merges or builds anything. Equal keys are compared as read
  (`1` and `0x1` repeat; so do `1` and `true`, which are equal in Python).
- **Paths from parent links.** `compose_node` records each node's parent where it is defined, so
  every reported location is a real path, even for a mapping the final document drops.
  Previously such a location came out as `?`.
- **Lines inside `!!omap` and `!!pairs`.** These lists record lines too.
- **Deep nesting.** Nesting too deep to read raises `SchemaError`, not `RecursionError`.
- **Typing.** The loader class lives in the private module `graticule._yamlloader`, which
  subclasses `yaml.SafeLoader` directly and is imported only when a file is loaded. mypy now
  checks it against the PyYAML stubs. Two overrides carry `type: ignore`, because the stubs
  declare `compose_node`'s `index` and `compose_mapping_node`'s `anchor` with the wrong types.

Correction to D23: keying the side table by `id()` is safe for a different reason than D23 gave.
Containers that PyYAML builds and then drops, such as the value of an overridden key, are not
part of the loaded document. They stay alive because PyYAML's constructor keeps every object it
builds until loading ends, so no id is reused while the table is filled. Validation only asks
about containers in the document, which the caller holds.

## References and resolvers

### D25. Resolvers are registered explicitly; there is no discovery

*Decided while scoping #6.*

DESIGN.md §8 had planned opt-in discovery of resolvers through a `graticule.resolvers` entry-point
group (`discover_resolvers=True`). It was dropped before it was built, and it is not planned for
later.

- **Resolvers need configuration that an entry point can't pass.** A resolver is usually built
  around a client (`HvacResolver(client)`) and chooses its auth from the query. An entry point can
  only name a zero-argument factory, so a discovered resolver would have to configure itself from
  environment variables. That is the kind of hidden default the design avoids everywhere else.
- **It would make `check()` need credentials.** Discovery would build every installed resolver
  at load time, so a factory that connects in its constructor would fail in CI, where `check()` is
  meant to run with no credentials. Graticule can't enforce a rule that factories do no I/O.
- **`check()` would depend on the environment.** Which schemes are known would depend on the
  packages installed, not on the configuration and the code, so CI and production could disagree.
- **Installing a package could break startup.** An unrelated package claiming the same scheme would
  make every engine that opted in fail with a duplicate-scheme error, and an explicit resolver
  couldn't override a discovered one.
- **It saves one import.** `resolvers=[HvacResolver.from_env()]` gives the same zero-configuration
  setup, and it can be type-checked, found with grep, and debugged.

Turned down as well: lazy discovery keyed by the scheme the reference names, in the way SQLAlchemy
finds dialects. It avoids building unused resolvers, but the reference path has nowhere to carry
configuration, so the first objection still applies.

### D26. `sensitive` and `validate` are optional members, read only if present

*Decided in #6.*

DESIGN.md §8 lists `sensitive` (default `True`) and `validate` as part of the `Resolver` protocol,
but a `typing.Protocol` has no optional members: a class that left either out would fail to type
check. The exported `Resolver` declares only `scheme` (as a read-only property, so a plain class
attribute satisfies it) and `resolve`, and the engine reads the other two with `getattr`.
Turned down: an abstract base class to inherit from, which would make every third-party resolver
depend on Graticule at runtime for no gain in checking.

Resolvers are checked when the engine is built, so a mistake surfaces at startup rather than on the
first lookup of a reference. An object without a valid `scheme` string or a callable `resolve`,
with a `sensitive` that is not a bool, or with a `validate` that is not callable raises `TypeError`,
like any other argument of the wrong kind (`Dimension` does the same). One `TypeError` lists every
such object, and any duplicated scheme among the rest, rather than stopping at the first. An
invalid scheme string is reported in the same error, not as a separate `ValueError`, so that one
error covers the whole `resolvers` argument. A truthy non-bool `sensitive` such as `"no"` is
refused rather than coerced, because a wrong guess would either leak a secret or hide a plain
value.

Each attribute is read exactly once, at registration, and the engine keeps the result. The review
of PR #16 found that reading `sensitive` again on every lookup let code turn masking off on a
registered resolver (`resolver.sensitive = False`) after the check had passed, and made the
engine's behavior depend on mutable state outside it. `resolvers=None` is accepted as "no
resolvers"; unlike `ambient=None` it has no second meaning.

### D27. Duplicate schemes raise a new `DuplicateSchemeError`

*Decided in #6.*

The design said two resolvers for one scheme is an error but named none. None of the §10 errors
fits: `ResolverError` and `UnknownSchemeError` are about one lookup and carry its key and cell.
`DuplicateSchemeError` is a `GraticuleError` and, like `RefError`, also a `ValueError`, since it is
raised for a bad argument. It names every duplicated scheme at once, not just the first, in keeping
with reporting every problem together. Registering the same resolver object twice is a duplicate
too: it is almost certainly a mistake, and refusing it is simpler than defining when two entries
are "the same".

Schemes match exactly, without case folding. URI schemes are case-insensitive in RFC 3986, but
folding would be a silent normalization; `Vault:` versus `vault` is reported as an unknown scheme.

### D28. Resolver failures hide the original message; `Secret` masks results

*Decided in #6.*

`ResolverError` is chained to the resolver's exception (`raise ... from exc`) and carries the key,
the cell, the rule, the reference and `cause_type`, the exception's type name. Its own message names the original exception's type but not
its message, because a resolver's message may quote the data it fetched (a JSON decode error, a
`KeyError` on a field). The details are still one `__cause__` away in a traceback, which is the
resolver's output rather than Graticule's. Only `Exception` is wrapped: `KeyboardInterrupt` and
`SystemExit` pass through unchanged.

`Secret` masks `repr`, `str` and formatting as `**********`, so a secret logged by accident,
printed in a container, or shown in a traceback's captured locals stays hidden. It compares and
hashes by value so results can be checked in tests and used as keys. A resolver that already
returns a `Secret` is not wrapped again, and a non-sensitive resolver may return one. Resolver
results are not copied (unlike rule values, D1): the resolver owns them and may cache them, so a
caching resolver should hand out copies of mutable results.

A `Secret` is true when its value is, so `if not password:` catches an empty secret. This reveals
only whether the value is empty, which code can learn anyway; an always-true `Secret` would turn a
missing password into a silent pass. Equality is not constant-time: `Secret` is a container for
any value, not a tool for comparing credentials.

Graticule never shows a resolver's `repr`, which may hold a token or a cache of fetched values:
messages name resolvers by class, and the frame that calls a resolver holds only a registration
whose `repr` is masked. Traceback tools that capture locals (Sentry, rich) would otherwise print
it. The resolver's own frames and `repr` are outside Graticule's control, so DESIGN.md §8 asks
resolver authors not to show fetched data in a `repr`.

## Explaining

### D30. `explain()` reports ambiguity and gaps instead of raising, and aligns by a fixed gap

*Decided in #7.*

`explain()` validates the query exactly as `resolve()` does, so a bad query raises the same error
with the same message. An ambiguous or undefined cell, though, is the thing a user most needs
explained, so it returns an `Explanation` whose `outcome` says so rather than raising
`AmbiguityError` or `UndefinedError`. `outcome` and `winner` are derived from `maximal` (the
winner alone, or every tied rule) rather than stored. `Explanation` is public and can be built
directly, so its constructor checks that the parts agree with each other and with the cell (each
rule matches or not as its group says, `by` and `dimensions` are exactly what the cell implies, no
rule appears twice) and raises `ValueError` listing every disagreement. It cannot know a key's
full rule set, so it does not check that every rule is present.

For an ambiguous cell the tied rules are labelled `TIED` and shown with their values, since equal
values still tie (D11) and seeing them is the quickest way to tell a harmless overlap from a real
one. A beaten rule records the maximal rules that dominate it (`by`); with a winner that is just
the winner, but in an ambiguous cell a rule can be beaten by only some of the tied rules.

The text format follows DESIGN.md §9 with one change: columns are separated by a fixed three
spaces, the gap the example already used before the note. The example had six spaces after the
`when` column, which no general rule reproduces, so the example was updated to match. The source
column is left out when no rule has a source. Column widths count terminal columns, so wide East
Asian characters in a dimension value keep the columns aligned. Values are shown in YAML flow
style as an author would have written them: strings double-quoted, `true`, `null`, `.inf`, dates in
ISO format, bytes as `!!binary` base64, and a reference as `ref scheme:path`. Only values a
hand-built schema can hold fall back to `repr`. The ambiguous header says how many rules tie
("2 rules tie for most specific") rather than how many match, since the beaten rules are listed
right below it. Its suggested `when` comes from the same helper as `AmbiguityError`'s, so the two
cannot drift apart. An explanation holds copies of the rules, like `AmbiguityError` (D1); its
fields are fixed, but a list or mapping value inside a rule is not frozen, and equality ignores
rules' sources, as `Rule`'s does.

## Checking

### D31. What counts as dead, and which references `check()` examines

*Decided in #8.*

DESIGN.md §7 defined a dead rule as one that "never wins in any cell", and issue #8 asked for a
rule that is "only dead within a slice" to be reported. Both were narrowed.

A dead rule is one that is never *maximal* in any cell of the **whole space**, whatever the scope
of the check. The first version counted only cells in scope, and review of the branch showed the
cost: with a default and an `env: production` override, every check of a production engine
warned that the default was dead, though staging selects it and it cannot be deleted. That is the
most common layout, so the warning would have been noise on every production CI run. With the
whole space, a dead rule always means "delete me and no lookup changes", and the check reports the
same dead rules from every scope (including rules that match nothing in scope, which can be deleted
as well). Rules beaten everywhere in one slice are no longer reported; if that proves useful it
can come back as a separate, explicitly scoped finding. Scanning the whole space costs at most
the unbound check's time, which §7 already accepts.

A rule that only ties is not dead either. It never wins, but it is one of the rules the author
meant, and the fix (a rule for the intersection) is the one the ambiguity already suggests.

References are checked only in rules that are maximal somewhere **in scope**: the rules a lookup
in scope can select, counting those that tie, since one of them will win once the tie is settled.
Checking every rule would make a production check fail over a staging-only scheme whose resolver
the production process doesn't register, and would let a dead rule (a warning) make `ok` false.
`validate()` runs once per rule, not once per cell, since it sees only the reference. It is read
at registration with the other optional members (D26) and kept on `Registered`.

`InvalidRef.error` is text (the exception's type and message), not the exception object. An
exception holds its traceback, and through it the frames and locals of the resolver, which a
report that is kept, compared or pickled should not carry. `validate()` is static and sees only
the reference, so its message, unlike `resolve()`'s (D28), cannot quote fetched data and is shown.
It is stored as written; `str()` escapes line breaks so that each finding stays on one line. If
the message itself cannot be built, only the type is given. Only `Exception` is caught, as in
`resolve()`.

Findings are small frozen dataclasses (`Gap`, `Ambiguity`, `DeadRule`, `UnknownScheme`,
`InvalidRef`) rather than the plain tuples §7 sketched, so they can be read by name, carry their
own `str()`, and can change shape when results are collapsed into regions (#9) without breaking
positional unpacking. Unlike `Explanation` (D30), a report or finding built directly is not
checked for consistency: a finding describes a whole-space search it cannot repeat, so there is
little it could check beyond shape. The slice is validated by the same code as `bind()`, with a
`check:` prefix in messages, and the report records the resulting `scope`. The check is brute
force as §7 says: about 1 s for 2,048 cells × 30 keys × 10 rules.

## Project

### D17. Licensing and contributions: Apache-2.0 with a DCO

*Decided when the project was scaffolded.*

Apache-2.0 rather than MIT for its explicit patent grant and patent-retaliation clause: contributors
are likely to work for companies that hold patents, and the grant protects every user. Contributions
come in under the same license (Apache-2.0 §5), and each commit is signed off under the Developer
Certificate of Origin, which certifies the contributor has the right to submit it. A CLA was turned
down as heavier than the project needs and off-putting to contributors.

### D18. Python 3.11 and later, no runtime dependencies

*Decided when the project was scaffolded.*

3.11 is the oldest CPython still maintained. `requires-python` has no upper bound, because upper
bounds cause resolution trouble for users. The core has no dependencies; YAML support is an
optional extra imported lazily.

### D29. tox environments install from `uv.lock`

*Decided 2026-12-29, after a new types-pyyaml release broke CI's type check with no change of ours.*

tox used to resolve each environment's dependency group afresh, so CI could pick up a release newer
than `uv.lock` pins even under `uv run --locked`. Every tox environment now uses tox-uv's
`uv-venv-lock-runner`, which runs `uv sync --locked`: CI and local runs use exactly the locked
versions, and a new release reaches CI only when someone updates the lock. Tests still run against a
built wheel rather than an editable install, and the lint environment does not install the project.
The cost is that the lock must be refreshed (`uv lock --upgrade`) to test against new releases.
