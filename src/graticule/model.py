"""Immutable data model: dimensions, rules, references and the validated schema (DESIGN.md §3)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from graticule.errors import RefError

__all__ = ["Dimension", "Ref", "Rule", "Schema", "SourceLocation"]

# RFC 3986 scheme syntax: a letter, then letters, digits, "+", "-" or ".".
SCHEME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")


@dataclass(frozen=True, slots=True)
class Ref:
    """A reference to a value fetched later by the resolver for ``scheme`` (DESIGN.md §8).

    ``vault:secret/x#y`` has scheme ``vault`` and path ``secret/x#y``. The path is opaque to
    Graticule; its meaning is up to the resolver.
    """

    scheme: str
    path: str

    def __post_init__(self) -> None:
        if not SCHEME_PATTERN.fullmatch(self.scheme):
            raise RefError(f"invalid ref scheme {self.scheme!r}")
        if not self.path:
            raise RefError("ref path must not be empty")

    @classmethod
    def parse(cls, text: str) -> Ref:
        """Parse ``"scheme:path"``. Raise :class:`RefError` if the text is not of that form."""
        scheme, sep, path = text.partition(":")
        if not sep or not SCHEME_PATTERN.fullmatch(scheme):
            raise RefError(f"ref {text!r} has no 'scheme:' prefix")
        if not path:
            raise RefError(f"ref {text!r} has an empty path")
        return cls(scheme, path)

    def __str__(self) -> str:
        return f"{self.scheme}:{self.path}"


@dataclass(frozen=True, slots=True)
class SourceLocation:
    """Where a rule was written, e.g. ``graticule.yaml:24``. Filled in by file loaders."""

    path: str
    line: int

    def __str__(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass(frozen=True, slots=True)
class Dimension:
    """A named axis with a finite, ordered set of values (DESIGN.md §3, §6)."""

    name: str
    values: tuple[str, ...]
    ambient: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.values, str):
            raise TypeError("Dimension values must be a sequence of strings, not a string")
        object.__setattr__(self, "values", tuple(self.values))


@dataclass(frozen=True, slots=True)
class Rule:
    """One ``(key, when, value)`` rule (DESIGN.md §3).

    ``when`` is a read-only mapping of dimension name to value, in the order the author wrote it.
    ``value`` is the selected value as written, except that a ``ref`` mapping has become a
    :class:`Ref` and a ``literal`` wrapper has been removed. The value is held as written, not
    frozen, so code that hands it out to callers must copy mutable values (DESIGN.md §4).
    """

    key: str
    when: Mapping[str, str]
    value: Any
    source: SourceLocation | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "when", MappingProxyType(dict(self.when)))

    # MappingProxyType cannot be pickled, so rebuild from a plain dict. This also makes
    # copy.copy and copy.deepcopy work.
    def __reduce__(self) -> tuple[Any, ...]:
        return (Rule, (self.key, dict(self.when), self.value, self.source))

    # ``when`` is a mapping and ``value`` may be a list or dict, so rules are not hashable.
    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class Schema:
    """A validated configuration: its dimensions and each key's rules, in document order."""

    dimensions: Mapping[str, Dimension]
    keys: Mapping[str, tuple[Rule, ...]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "dimensions", MappingProxyType(dict(self.dimensions)))
        object.__setattr__(
            self, "keys", MappingProxyType({k: tuple(v) for k, v in self.keys.items()})
        )

    def __reduce__(self) -> tuple[Any, ...]:
        return (Schema, (dict(self.dimensions), dict(self.keys)))

    __hash__ = None  # type: ignore[assignment]
