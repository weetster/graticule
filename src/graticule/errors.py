"""The Graticule error hierarchy (DESIGN.md §10).

Every exception the library raises derives from :class:`GraticuleError`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from graticule.model import Rule, SourceLocation

__all__ = [
    "AmbientOverrideError",
    "AmbiguityError",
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
        # The union of the competing `when`s is consistent (they all agree with the cell) and
        # strictly contains each of them, so a rule with that `when` dominates every one.
        union = {name: value for rule in self.rules for name, value in rule.when.items()}
        intersection = {name: self.cell[name] for name in self.cell if name in union}
        lines = [
            f"{key} @ {format_assignment(self.cell)}: "
            f"{len(self.rules)} rules match and none is more specific than the others:"
        ]
        for rule in self.rules:
            where = f"  ({rule.source})" if rule.source is not None else ""
            lines.append(f"  {format_assignment(rule.when)}{where}")
        lines.append(f"add a rule for {format_assignment(intersection)} to decide")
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


class ResolverError(GraticuleError):
    """A resolver failed while dereferencing a reference."""


class UnknownSchemeError(GraticuleError):
    """No resolver is registered for a reference's scheme."""


def format_assignment(assignment: Mapping[str, str]) -> str:
    """Format a cell or a ``when`` as ``{env: production, site: cloud}``."""
    return "{" + ", ".join(f"{name}: {value}" for name, value in assignment.items()) + "}"
