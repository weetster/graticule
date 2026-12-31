"""The Graticule error hierarchy (DESIGN.md §10).

Every error about a configuration, a lookup or a resolver derives from :class:`GraticuleError`.
Arguments of the wrong kind passed by code, such as an object that is not a resolver, raise
:class:`TypeError` as usual in Python.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from graticule.model import Ref, Rule, SourceLocation

__all__ = [
    "AmbientOverrideError",
    "AmbiguityError",
    "DuplicateSchemeError",
    "GraticuleError",
    "IncompleteQueryError",
    "RebindError",
    "RefError",
    "ResolverError",
    "SchemaError",
    "SchemaProblem",
    "UndefinedError",
    "UnknownDimensionError",
    "UnknownKeyError",
    "UnknownSchemeError",
]


class GraticuleError(Exception):
    """Base class for every error raised by Graticule."""


@dataclass(frozen=True, slots=True)
class SchemaProblem:
    """One problem found while validating a configuration document.

    ``location`` is a readable path into the document, such as ``keys.db.user[2].when.env``.
    An empty location refers to the document itself. ``source`` is the file and line, when the
    document was read from a file.
    """

    location: str
    message: str
    source: SourceLocation | None = None

    def __str__(self) -> str:
        parts = [str(self.source)] if self.source is not None else []
        if self.location:
            parts.append(self.location)
        return ": ".join([*parts, self.message])


class SchemaError(GraticuleError):
    """The configuration document is invalid.

    Load-time validation collects every problem it finds, so ``problems`` lists all of them,
    not just the first.
    """

    problems: tuple[SchemaProblem, ...]

    def __init__(self, problems: Iterable[SchemaProblem]) -> None:
        self.problems = tuple(problems)
        count = len(self.problems)
        header = f"invalid configuration ({count} problem{'' if count == 1 else 's'})"
        super().__init__("\n  ".join([header + ":", *map(str, self.problems)]))


class RefError(GraticuleError, ValueError):
    """A reference is malformed, e.g. ``{ref: ...}`` with extra keys or no ``scheme:`` prefix.

    Also a :class:`ValueError`, since it is raised for a bad argument to :class:`Ref`.
    """


class UndefinedError(GraticuleError):
    """No rule for the key matches the query (a gap).

    ``key`` is the key and ``cell`` the full query, in the schema's dimension order.
    """

    key: str
    cell: Mapping[str, str]

    def __init__(self, key: str, cell: Mapping[str, str]) -> None:
        self.key = key
        self.cell = MappingProxyType(dict(cell))
        super().__init__(f"{key} @ {format_assignment(self.cell)}: no rule matches")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell)))


class AmbiguityError(GraticuleError):
    """More than one maximal rule matches the query.

    ``rules`` holds every competing maximal rule, in document order. The message suggests the
    ``when`` of a rule that would dominate them all.
    """

    key: str
    cell: Mapping[str, str]
    rules: tuple[Rule, ...]

    def __init__(self, key: str, cell: Mapping[str, str], rules: Iterable[Rule]) -> None:
        self.key = key
        self.cell = MappingProxyType(dict(cell))
        self.rules = tuple(rules)
        deciding = deciding_when(self.cell, self.rules)
        lines = [
            f"{key} @ {format_assignment(self.cell)}: "
            f"{len(self.rules)} rules match and none is more specific than the others:"
        ]
        for rule in self.rules:
            where = f"  ({rule.source})" if rule.source is not None else ""
            lines.append(f"  {format_assignment(rule.when)}{where}")
        lines.append(f"add a rule for {format_assignment(deciding)} to decide")
        super().__init__("\n".join(lines))

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell), self.rules))


class IncompleteQueryError(GraticuleError):
    """A lookup omitted a declared dimension, or construction omitted an ambient one."""


class UnknownDimensionError(GraticuleError):
    """A query, binding or ambient mapping named a dimension or value that is not valid there."""


class AmbientOverrideError(GraticuleError):
    """A lookup or binding tried to set an ambient dimension."""


class RebindError(GraticuleError):
    """A bound view was asked to set a dimension it has already fixed with :meth:`bind`."""


class UnknownKeyError(GraticuleError):
    """The requested key is not defined in the configuration."""


class _DereferenceError(GraticuleError):
    """Common shape of the errors raised while dereferencing the selected reference.

    ``key`` and ``cell`` say where the lookup was, ``rule`` is the winning rule, and ``ref`` is
    the reference it selected. The message names them, never a resolved value.
    """

    key: str
    cell: Mapping[str, str]
    rule: Rule
    ref: Ref

    def __init__(self, key: str, cell: Mapping[str, str], rule: Rule, ref: Ref) -> None:
        self.key = key
        self.cell = MappingProxyType(dict(cell))
        self.rule = rule
        self.ref = ref
        where = f" at {rule.source}" if rule.source is not None else ""
        super().__init__(
            f"{key} @ {format_assignment(self.cell)}: {self._problem()} "
            f"(rule {format_assignment(rule.when)}{where})"
        )

    def _problem(self) -> str:  # pragma: no cover - overridden by every subclass
        raise NotImplementedError

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell), self.rule, self.ref))


class ResolverError(_DereferenceError):
    """A resolver raised an exception while dereferencing a reference.

    The resolver's exception is chained as ``__cause__``, and ``cause_type`` names its type. The
    message names only the type, since the resolver's own message may quote data it fetched.
    """

    cause_type: str

    def __init__(
        self,
        key: str,
        cell: Mapping[str, str],
        rule: Rule,
        ref: Ref,
        cause_type: str = "an error",
    ) -> None:
        self.cause_type = cause_type
        super().__init__(key, cell, rule, ref)

    def _problem(self) -> str:
        return f"resolving {self.ref} raised {self.cause_type}"

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell), self.rule, self.ref, self.cause_type))


class UnknownSchemeError(_DereferenceError):
    """No resolver is registered for the scheme of the selected reference.

    ``schemes`` lists the schemes that do have a resolver.
    """

    schemes: tuple[str, ...]

    def __init__(
        self,
        key: str,
        cell: Mapping[str, str],
        rule: Rule,
        ref: Ref,
        schemes: Iterable[str] = (),
    ) -> None:
        self.schemes = tuple(schemes)
        super().__init__(key, cell, rule, ref)

    def _problem(self) -> str:
        known = ", ".join(repr(s) for s in self.schemes) or "none"
        return f"no resolver for scheme {self.ref.scheme!r} in {self.ref} (registered: {known})"

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell), self.rule, self.ref, self.schemes))


class DuplicateSchemeError(GraticuleError, ValueError):
    """More than one resolver was registered for the same scheme.

    ``schemes`` maps each such scheme to the resolvers that claimed it, described by class name.
    Also a :class:`ValueError`, since it is raised for a bad ``resolvers`` argument.
    """

    schemes: Mapping[str, tuple[str, ...]]

    def __init__(self, schemes: Mapping[str, Iterable[str]]) -> None:
        self.schemes = MappingProxyType({s: tuple(found) for s, found in schemes.items()})
        claims = "; ".join(
            f"{scheme!r} by {', '.join(found)}" for scheme, found in self.schemes.items()
        )
        super().__init__(f"more than one resolver for the same scheme: {claims}")

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (dict(self.schemes),))


def format_assignment(assignment: Mapping[str, str]) -> str:
    """Format a cell or a ``when`` as ``{env: production, site: cloud}``."""
    return "{" + ", ".join(f"{name}: {value}" for name, value in assignment.items()) + "}"


def deciding_when(cell: Mapping[str, str], rules: Iterable[Rule]) -> dict[str, str]:
    """The ``when`` of a rule that would dominate every one of ``rules``, tied at ``cell``.

    The union of the tied ``when``s is consistent (they all agree with the cell) and strictly
    contains each of them, so a rule with that ``when`` dominates every one. It is given in the
    cell's dimension order.
    """
    constrained = {name for rule in rules for name in rule.when}
    return {name: value for name, value in cell.items() if name in constrained}
