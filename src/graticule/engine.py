"""The resolution engine: selecting one value for a key at a cell (DESIGN.md §5, §6)."""

from __future__ import annotations

import copy
import itertools
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NoReturn

from graticule.check import (
    Ambiguity,
    CheckReport,
    DeadRule,
    Gap,
    InvalidRef,
    UnknownScheme,
)
from graticule.errors import (
    AmbientOverrideError,
    AmbiguityError,
    IncompleteQueryError,
    RebindError,
    ResolverError,
    UndefinedError,
    UnknownDimensionError,
    UnknownKeyError,
    UnknownSchemeError,
    format_assignment,
)
from graticule.explain import BeatenRule, Explanation, UnmatchedRule
from graticule.loader import YamlSource, load_schema
from graticule.model import Dimension, Ref, Rule, Schema
from graticule.resolvers import Registered, Resolver, Secret, registry
from graticule.schema import check_schema, parse_schema

__all__ = ["Graticule"]

# Values returned without copying: immutable scalars and references.
_IMMUTABLE = (str, int, float, bool, type(None), bytes, Ref)


class Graticule:
    """An immutable engine that selects one value per key from a validated schema.

    Construct one with :meth:`load` or :meth:`from_dict`, or from an already validated
    :class:`Schema`. With ``ambient`` given, every ambient dimension is fixed to the given value
    and lookups supply only the declared dimensions. With ``ambient=None`` the engine is
    *unbound*: every dimension, ambient or not, is supplied per lookup. ``resolvers`` registers
    the resolvers that :meth:`resolve` uses to dereference references, one per scheme.

    Engines are immutable and safe to share across threads. :meth:`bind` returns a new view.
    The engine deep-copies every list and mapping value when it is built, so later changes to
    the caller's document do not reach it. Copying or deep-copying an engine returns the engine
    itself; pickling rebuilds it.
    """

    __slots__ = ("_ambient", "_bound", "_fixed", "_resolvers", "_rules", "_schema")

    _schema: Schema
    # Ambient dimension names that lookups may not set (empty for an unbound engine).
    _ambient: frozenset[str]
    # Dimensions fixed by bind(), and every fixed coordinate (ambient and bound), in schema order.
    _bound: Mapping[str, str]
    _fixed: Mapping[str, str]
    # Each key's rules with their `when` as a set of pairs, for the domination check.
    _rules: Mapping[str, tuple[tuple[Rule, frozenset[tuple[str, str]]], ...]]
    # The registered resolvers and their sensitivity, by scheme, in registration order.
    _resolvers: Mapping[str, Registered]

    def __init__(
        self,
        schema: Schema,
        *,
        ambient: Mapping[str, str] | None = None,
        resolvers: Iterable[Resolver] | None = (),
    ) -> None:
        """Build an engine from a schema. Raise :class:`SchemaError` if it is inconsistent.

        ``resolvers=None`` is the same as no resolvers. Raise :class:`TypeError` listing every
        item of ``resolvers`` that is not a resolver, and :class:`DuplicateSchemeError` if two of
        them claim the same scheme.
        """
        check_schema(schema)
        by_scheme = registry(resolvers)
        # Own the values: deep-copy them so the caller's objects can't change the engine.
        schema = Schema(
            schema.dimensions,
            {
                key: tuple(_copy_rule(rule) for rule in key_rules)
                for key, key_rules in schema.keys.items()
            },
        )
        ambient_names = frozenset(n for n, d in schema.dimensions.items() if d.ambient)
        if ambient is None:
            fixed: dict[str, str] = {}
            ambient_names = frozenset()
        else:
            _check_ambient(schema.dimensions, ambient_names, ambient)
            fixed = {n: ambient[n] for n in schema.dimensions if n in ambient}
        rules = MappingProxyType(
            {
                key: tuple((rule, frozenset(rule.when.items())) for rule in key_rules)
                for key, key_rules in schema.keys.items()
            }
        )
        self._init(
            schema,
            ambient_names,
            MappingProxyType({}),
            MappingProxyType(fixed),
            rules,
            by_scheme,
        )

    def _init(
        self,
        schema: Schema,
        ambient: frozenset[str],
        bound: Mapping[str, str],
        fixed: Mapping[str, str],
        rules: Mapping[str, tuple[tuple[Rule, frozenset[tuple[str, str]]], ...]],
        resolvers: Mapping[str, Registered],
    ) -> None:
        if hasattr(self, "_schema"):
            # __init__ called again on a built engine: refuse rather than change it in place.
            raise AttributeError(f"{type(self).__name__} is immutable")
        object.__setattr__(self, "_schema", schema)
        object.__setattr__(self, "_ambient", ambient)
        object.__setattr__(self, "_bound", bound)
        object.__setattr__(self, "_fixed", fixed)
        object.__setattr__(self, "_rules", rules)
        object.__setattr__(self, "_resolvers", resolvers)

    @classmethod
    def load(
        cls,
        source: YamlSource,
        *,
        ambient: Mapping[str, str] | None = None,
        resolvers: Iterable[Resolver] | None = (),
    ) -> Graticule:
        """Read a YAML configuration file (a path or an open stream) and build an engine from it.

        Each rule records the file and line it was written at. Raise :class:`SchemaError` listing
        every problem, each with its line, if the file is invalid. Needs PyYAML (the
        ``graticule[yaml]`` extra): without it, raise :class:`ImportError`.
        """
        return cls(load_schema(source), ambient=ambient, resolvers=resolvers)

    @classmethod
    def from_dict(
        cls,
        data: object,
        *,
        ambient: Mapping[str, str] | None = None,
        resolvers: Iterable[Resolver] | None = (),
    ) -> Graticule:
        """Validate a configuration document (plain Python data) and build an engine from it.

        Raise :class:`SchemaError` listing every problem if the document is invalid.
        """
        return cls(parse_schema(data), ambient=ambient, resolvers=resolvers)

    # -- inspection ----------------------------------------------------------------------------

    @property
    def dimensions(self) -> Mapping[str, Dimension]:
        """Every dimension in the schema, in declaration order, ambient ones included."""
        return self._schema.dimensions

    @property
    def keys(self) -> Sequence[str]:
        """Every key in the schema, in document order."""
        return tuple(self._schema.keys)

    @property
    def fixed(self) -> Mapping[str, str]:
        """The coordinates this engine fixes: the ambient values, then any bound with bind()."""
        return self._fixed

    def __repr__(self) -> str:
        return f"<Graticule {len(self._schema.keys)} keys, fixed {format_assignment(self._fixed)}>"

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    # An immutable engine is its own copy. Pickling rebuilds it from the schema, the ambient
    # values, the resolvers and the bound dimensions, which needs every value and every resolver
    # to be picklable.
    def __copy__(self) -> Graticule:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> Graticule:
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        # An unbound engine has no ambient names; with no ambient dimensions, None and {} agree.
        ambient = {n: self._fixed[n] for n in self._ambient} if self._ambient else None
        resolvers = tuple(entry.resolver for entry in self._resolvers.values())
        return (_rebuild, (type(self), self._schema, ambient, resolvers, dict(self._bound)))

    # -- lookups -------------------------------------------------------------------------------

    def resolve(self, key: str, /, **declared: str) -> Any:
        """Select the value of ``key`` at the cell given by the fixed and ``declared`` coordinates.

        A list or mapping value is returned as a deep copy, so changing it affects nothing else.
        A :class:`Ref` is dereferenced by the resolver registered for its scheme, which receives
        the full cell as its query. A sensitive resolver's result is wrapped in :class:`Secret`.
        Raise :class:`UnknownSchemeError` if no resolver handles the scheme, and
        :class:`ResolverError`, chained to the resolver's exception, if the resolver fails.
        """
        cell = self._cell(key, declared)
        rule = self._select(key, cell)
        if isinstance(rule.value, Ref):
            return self._dereference(key, cell, rule, rule.value)
        return _copy_value(rule.value)

    def explain(self, key: str, /, **declared: str) -> Explanation:
        """Explain how ``key`` is selected at the cell given by the fixed and ``declared`` values.

        The lookup is validated exactly as :meth:`resolve` validates it, but an ambiguous or
        undefined cell is explained rather than raised. No resolver is called: a reference is
        shown as written. The explanation holds copies of the rules, not the engine's own.
        """
        cell = self._cell(key, declared)
        rules = self._rules[key]
        matching, maximal = _maximal(rules, cell)
        copies = {id(rule): _copy_rule(rule) for rule, _ in rules}
        winners = tuple(copies[id(rule)] for rule, _ in maximal)
        beaten = tuple(
            BeatenRule(
                copies[id(rule)],
                tuple(copies[id(top)] for top, top_pairs in maximal if pairs < top_pairs),
            )
            for rule, pairs in matching
            if not any(rule is top for top, _ in maximal)
        )
        unmatched = tuple(
            UnmatchedRule(
                copies[id(rule)],
                tuple(name for name, value in rule.when.items() if cell[name] != value),
            )
            for rule, _ in rules
            if not any(rule is match for match, _ in matching)
        )
        return Explanation(key, cell, winners, beaten, unmatched)

    def check(self, /, **slice: str) -> CheckReport:
        """Check every key at every cell in scope, by brute force (DESIGN.md §7).

        The scope is every cell consistent with the engine's fixed coordinates and ``slice``: the
        whole space on an unbound engine. ``slice`` is validated as :meth:`bind` validates it, so
        it cannot set an ambient or bound dimension. Gaps and ambiguities are found in scope, and
        each reference a rule can select in scope is checked against the registered schemes and,
        if its resolver has one, the resolver's ``validate``. No resolver's ``resolve`` is called.
        Dead rules do not depend on the scope: a rule is dead only if it is selected nowhere in
        the whole space, so that every dead rule reported can be deleted.
        """
        self._check_coordinates("check: ", slice)
        given = {**self._fixed, **slice}
        dimensions = self._schema.dimensions
        scope = {name: given[name] for name in dimensions if name in given}

        copies: dict[int, Rule] = {}

        def copy_of(rule: Rule) -> Rule:
            if id(rule) not in copies:
                copies[id(rule)] = _copy_rule(rule)
            return copies[id(rule)]

        gaps: list[Gap] = []
        ambiguities: list[Ambiguity] = []
        dead: list[DeadRule] = []
        unknown: list[UnknownScheme] = []
        invalid: list[InvalidRef] = []
        for key, rules in self._rules.items():
            # Rules maximal in some cell of the whole space, and in some cell in scope.
            alive: set[int] = set()
            selectable: set[int] = set()
            for values in itertools.product(*(d.values for d in dimensions.values())):
                cell = dict(zip(dimensions, values, strict=True))
                maximal = _maximal(rules, cell)[1]
                alive.update(id(rule) for rule, _ in maximal)
                if any(cell[name] != value for name, value in scope.items()):
                    continue
                selectable.update(id(rule) for rule, _ in maximal)
                if not maximal:
                    gaps.append(Gap(key, cell))
                elif len(maximal) > 1:
                    ambiguities.append(Ambiguity(key, cell, tuple(copy_of(r) for r, _ in maximal)))
            for rule, _ in rules:
                if id(rule) not in alive:
                    dead.append(DeadRule(key, copy_of(rule)))
                if id(rule) not in selectable or not isinstance(rule.value, Ref):
                    continue
                entry = self._resolvers.get(rule.value.scheme)
                if entry is None:
                    unknown.append(UnknownScheme(key, copy_of(rule), rule.value.scheme))
                    continue
                if entry.validate is None:
                    continue
                try:
                    entry.validate(rule.value)
                except Exception as exc:
                    invalid.append(InvalidRef(key, copy_of(rule), _describe_error(exc)))
        return CheckReport(
            scope, tuple(gaps), tuple(ambiguities), tuple(dead), tuple(unknown), tuple(invalid)
        )

    def bind(self, /, **declared: str) -> Graticule:
        """Return a view of this engine with the given dimensions fixed as well.

        A view cannot set a dimension that is already fixed: an ambient one raises
        :class:`AmbientOverrideError` and a bound one raises :class:`RebindError`.
        """
        self._check_coordinates("bind: ", declared)
        bound = {**self._bound, **declared}
        fixed = {**self._fixed, **declared}
        order = list(self._schema.dimensions)
        view = object.__new__(type(self))
        view._init(
            self._schema,
            self._ambient,
            MappingProxyType({n: bound[n] for n in order if n in bound}),
            MappingProxyType({n: fixed[n] for n in order if n in fixed}),
            self._rules,
            self._resolvers,
        )
        return view

    # -- internals -----------------------------------------------------------------------------

    def _cell(self, key: str, declared: Mapping[str, str]) -> dict[str, str]:
        """Validate a lookup and return its full cell, in schema dimension order."""
        if key not in self._rules:
            raise UnknownKeyError(f"unknown key {key!r}")
        self._check_coordinates(f"{key}: ", declared)
        given = {**self._fixed, **declared}
        missing = [name for name in self._schema.dimensions if name not in given]
        if missing:
            known = {n: given[n] for n in self._schema.dimensions if n in given}
            raise IncompleteQueryError(
                f"{key} @ {format_assignment(known)}: "
                f"missing {_plural('dimension', missing)} {_names(missing)}"
            )
        return {name: given[name] for name in self._schema.dimensions}

    def _check_coordinates(self, prefix: str, declared: Mapping[str, str]) -> None:
        """Check names and values passed to a lookup, bind() or check(), worst problem first."""
        dimensions = self._schema.dimensions

        unknown = [n for n in declared if n not in dimensions]
        if unknown:
            raise UnknownDimensionError(
                f"{prefix}unknown {_plural('dimension', unknown)} {_names(unknown)} "
                f"(expected one of: {', '.join(dimensions)})"
            )
        ambient = [n for n in declared if n in self._ambient]
        if ambient:
            raise AmbientOverrideError(
                f"{prefix}cannot set ambient {_plural('dimension', ambient)} {_names(ambient)}; "
                f"this engine fixes {format_assignment({n: self._fixed[n] for n in ambient})}"
            )
        rebound = [n for n in declared if n in self._bound]
        if rebound:
            raise RebindError(
                f"{prefix}cannot set {_plural('dimension', rebound)} {_names(rebound)}; "
                f"this view is bound to {format_assignment({n: self._bound[n] for n in rebound})}"
            )
        for name, value in declared.items():
            _check_value(prefix, dimensions[name], value)

    def _dereference(self, key: str, cell: Mapping[str, str], rule: Rule, ref: Ref) -> Any:
        """Fetch the value ``ref`` names (DESIGN.md §8).

        No error may include that value. This frame's locals show up in tracebacks that capture
        them, so it holds no resolver (whose repr is user code), only its masked registration,
        and the value exists here only after the resolver has returned.
        """
        query = MappingProxyType(dict(cell))
        entry = self._resolvers.get(ref.scheme)
        if entry is None:
            raise UnknownSchemeError(key, query, rule, ref, self._resolvers)
        try:
            value = entry.resolver.resolve(ref, query)
        except Exception as exc:
            raise ResolverError(key, query, rule, ref, _type_name(exc)) from exc
        if entry.sensitive and not isinstance(value, Secret):
            return Secret(value)
        return value

    def _select(self, key: str, cell: Mapping[str, str]) -> Rule:
        """Return the single maximal matching rule (DESIGN.md §5 steps 1-3)."""
        maximal = [rule for rule, _ in _maximal(self._rules[key], cell)[1]]
        if not maximal:
            raise UndefinedError(key, cell)
        if len(maximal) > 1:
            # Copies, so the error does not hand out the engine's own value objects.
            raise AmbiguityError(key, cell, [_copy_rule(rule) for rule in maximal])
        return maximal[0]


_Pairs = frozenset[tuple[str, str]]


def _maximal(
    rules: Iterable[tuple[Rule, _Pairs]], cell: Mapping[str, str]
) -> tuple[list[tuple[Rule, _Pairs]], list[tuple[Rule, _Pairs]]]:
    """Return the rules matching ``cell`` and, of those, the maximal ones (DESIGN.md §5)."""
    matching = [
        (rule, pairs)
        for rule, pairs in rules
        if all(cell[name] == value for name, value in rule.when.items())
    ]
    maximal = [
        (rule, pairs) for rule, pairs in matching if not any(pairs < other for _, other in matching)
    ]
    return matching, maximal


def _rebuild(
    cls: type[Graticule],
    schema: Schema,
    ambient: Mapping[str, str] | None,
    resolvers: tuple[Resolver, ...],
    bound: Mapping[str, str],
) -> Graticule:
    """Unpickle an engine or view (see Graticule.__reduce__)."""
    engine = cls(schema, ambient=ambient, resolvers=resolvers)
    return engine.bind(**bound) if bound else engine


def _copy_value(value: Any) -> Any:
    """Deep-copy a value so the copy shares no mutable object with the original (DESIGN.md §4).

    Immutable scalars and references are returned as-is. A value that :func:`copy.deepcopy`
    cannot handle, such as a read-only ``MappingProxyType``, is copied structurally: dicts, lists,
    tuples and read-only mappings are rebuilt around copies of their contents, and anything else
    that can't be copied is shared as-is.
    """
    if isinstance(value, _IMMUTABLE):
        return value
    try:
        return copy.deepcopy(value)
    except (TypeError, copy.Error):
        pass
    if isinstance(value, MappingProxyType):
        return MappingProxyType({k: _copy_value(v) for k, v in value.items()})
    if type(value) is dict:
        return {k: _copy_value(v) for k, v in value.items()}
    if type(value) is list:
        return [_copy_value(v) for v in value]
    if type(value) is tuple:
        return tuple(_copy_value(v) for v in value)
    return value


def _copy_rule(rule: Rule) -> Rule:
    return Rule(rule.key, rule.when, _copy_value(rule.value), rule.source)


def _check_ambient(
    dimensions: Mapping[str, Dimension], ambient_names: frozenset[str], ambient: Mapping[str, str]
) -> None:
    unknown = [n for n in ambient if n not in dimensions]
    if unknown:
        raise UnknownDimensionError(
            f"ambient: unknown {_plural('dimension', unknown)} {_names(unknown)}"
        )
    declared = [n for n in ambient if n not in ambient_names]
    if declared:
        verb = "is not an ambient dimension" if len(declared) == 1 else "are not ambient dimensions"
        expected = ", ".join(n for n in dimensions if n in ambient_names) or "none"
        raise UnknownDimensionError(
            f"ambient: {_names(declared)} {verb} (ambient dimensions: {expected})"
        )
    for name, value in ambient.items():
        _check_value("ambient: ", dimensions[name], value)
    missing = [n for n in dimensions if n in ambient_names and n not in ambient]
    if missing:
        raise IncompleteQueryError(
            f"ambient: missing ambient {_plural('dimension', missing)} {_names(missing)}"
        )


def _check_value(prefix: str, dimension: Dimension, value: object) -> None:
    if value not in dimension.values:
        raise UnknownDimensionError(
            f"{prefix}{value!r} is not a value of dimension {dimension.name!r} "
            f"(expected one of: {', '.join(dimension.values)})"
        )


def _type_name(exc: BaseException) -> str:
    cls = type(exc)
    return (
        cls.__qualname__ if cls.__module__ == "builtins" else f"{cls.__module__}.{cls.__qualname__}"
    )


def _describe_error(exc: Exception) -> str:
    """Name an exception's type and give its message, or only its type if it has none or its
    ``__str__`` itself fails."""
    try:
        message = str(exc)
    except Exception:
        message = ""
    return f"{_type_name(exc)}: {message}" if message else _type_name(exc)


def _names(names: Sequence[str]) -> str:
    return ", ".join(repr(n) for n in names)


def _plural(word: str, items: Sequence[object]) -> str:
    return word if len(items) == 1 else word + "s"
