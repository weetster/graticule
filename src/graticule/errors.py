"""The Graticule error hierarchy (DESIGN.md §10).

Every exception the library raises derives from :class:`GraticuleError`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

__all__ = [
    "AmbientOverrideError",
    "AmbiguityError",
    "GraticuleError",
    "IncompleteQueryError",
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
    An empty location refers to the document itself.
    """

    location: str
    message: str

    def __str__(self) -> str:
        return f"{self.location}: {self.message}" if self.location else self.message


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
    """No rule for the key matches the query (a gap)."""


class AmbiguityError(GraticuleError):
    """More than one maximal rule matches the query."""


class IncompleteQueryError(GraticuleError):
    """A lookup omitted a declared dimension."""


class UnknownDimensionError(GraticuleError):
    """A query or binding named a dimension the schema does not declare."""


class AmbientOverrideError(GraticuleError):
    """A lookup tried to set an ambient dimension."""


class UnknownKeyError(GraticuleError):
    """The requested key is not defined in the configuration."""


class ResolverError(GraticuleError):
    """A resolver failed while dereferencing a reference."""


class UnknownSchemeError(GraticuleError):
    """No resolver is registered for a reference's scheme."""
