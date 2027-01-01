"""Static checking: what every key selects at every cell in scope (DESIGN.md §7)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from graticule.errors import deciding_when, format_assignment
from graticule.model import Ref, Rule

__all__ = ["Ambiguity", "CheckReport", "DeadRule", "Gap", "InvalidRef", "UnknownScheme"]


@dataclass(frozen=True, slots=True)
class Gap:
    """No rule for ``key`` matches ``cell``, so a lookup there raises :class:`UndefinedError`."""

    key: str
    cell: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "cell", MappingProxyType(dict(self.cell)))

    def __str__(self) -> str:
        return f"{self.key} @ {format_assignment(self.cell)}: no rule matches"

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell)))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class Ambiguity:
    """Several maximal rules for ``key`` match ``cell``, so a lookup there raises
    :class:`AmbiguityError`. ``rules`` holds them in document order."""

    key: str
    cell: Mapping[str, str]
    rules: tuple[Rule, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "cell", MappingProxyType(dict(self.cell)))
        object.__setattr__(self, "rules", tuple(self.rules))

    def __str__(self) -> str:
        tied = ", ".join(_where(rule) for rule in self.rules)
        deciding = format_assignment(deciding_when(self.cell, self.rules))
        return (
            f"{self.key} @ {format_assignment(self.cell)}: {len(self.rules)} rules tie "
            f"({tied}); add a rule for {deciding} to decide"
        )

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.key, dict(self.cell), self.rules))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class DeadRule:
    """``rule`` never wins or ties in any cell of the whole space: more specific rules beat it
    everywhere it matches, so deleting it changes no lookup. Dead rules do not depend on the
    scope of the check."""

    key: str
    rule: Rule

    def __str__(self) -> str:
        where = _where(self.rule)
        return f"{self.key} {where}: never selected; more specific rules cover it everywhere"

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class UnknownScheme:
    """``rule`` can be selected, and its value is a reference whose ``scheme`` has no resolver,
    so a lookup that selects it raises :class:`UnknownSchemeError`."""

    key: str
    rule: Rule
    scheme: str

    def __str__(self) -> str:
        return f"{self.key} {_where(self.rule)}: no resolver for scheme {self.scheme!r}"

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class InvalidRef:
    """``rule`` can be selected, and the resolver for its reference's scheme rejected the
    reference in ``validate()``. ``error`` names the exception's type and gives its message, as
    the resolver wrote it; ``str()`` escapes line breaks so that the finding stays on one line."""

    key: str
    rule: Rule
    error: str

    def __str__(self) -> str:
        ref = self.rule.value
        what = f"ref {ref}" if isinstance(ref, Ref) else "ref"
        error = self.error.replace("\r", "\\r").replace("\n", "\\n")
        return f"{self.key} {_where(self.rule)}: {what} rejected: {error}"

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class CheckReport:
    """What :meth:`Graticule.check` found, key by key and cell by cell.

    ``scope`` holds the coordinates the check fixed (the engine's ambient and bound values and the
    slice passed to ``check()``), in schema order; every other dimension took all of its values.
    Each list of findings is ordered by key, in document order, then by cell, in the order of the
    schema's dimensions and values, or by rule, in document order.

    Gaps, ambiguities, unknown schemes and invalid references are errors, found within the scope;
    dead rules are warnings, found over the whole space, so ``ok`` is true when only dead rules
    were found. Rules are copies, like those an :class:`Explanation` holds, and a rule that
    appears in several findings is the same copy in each. References are shown as written, never
    dereferenced. The findings are not checked against each other when a report is built
    directly.
    """

    scope: Mapping[str, str]
    gaps: tuple[Gap, ...] = ()
    ambiguities: tuple[Ambiguity, ...] = ()
    dead_rules: tuple[DeadRule, ...] = ()
    unknown_schemes: tuple[UnknownScheme, ...] = ()
    invalid_refs: tuple[InvalidRef, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "scope", MappingProxyType(dict(self.scope)))
        for name in ("gaps", "ambiguities", "dead_rules", "unknown_schemes", "invalid_refs"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @property
    def ok(self) -> bool:
        """True when there are no errors: no gaps, ambiguities, unknown schemes or invalid refs."""
        return not self.errors

    @property
    def errors(self) -> tuple[Gap | Ambiguity | UnknownScheme | InvalidRef, ...]:
        """Every error, in the order gaps, ambiguities, unknown schemes, invalid refs."""
        return (*self.gaps, *self.ambiguities, *self.unknown_schemes, *self.invalid_refs)

    @property
    def warnings(self) -> tuple[DeadRule, ...]:
        """Every warning: the dead rules."""
        return self.dead_rules

    def __str__(self) -> str:
        errors, warnings = len(self.errors), len(self.warnings)
        counts = [_count(errors, "error")] if errors else []
        if warnings:
            counts.append(_count(warnings, "warning"))
        lines = [f"check @ {format_assignment(self.scope)}: {', '.join(counts) or 'ok'}"]
        sections: Iterable[tuple[str, tuple[Any, ...]]] = (
            ("GAP", self.gaps),
            ("AMBIGUOUS", self.ambiguities),
            ("NO RESOLVER", self.unknown_schemes),
            ("INVALID REF", self.invalid_refs),
            ("DEAD RULE", self.dead_rules),
        )
        for label, findings in sections:
            lines.extend(f"  {label.ljust(11)} {finding}" for finding in findings)
        return "\n".join(lines)

    # MappingProxyType cannot be pickled, so rebuild from a plain dict.
    def __reduce__(self) -> tuple[Any, ...]:
        return (
            type(self),
            (
                dict(self.scope),
                self.gaps,
                self.ambiguities,
                self.dead_rules,
                self.unknown_schemes,
                self.invalid_refs,
            ),
        )

    __hash__ = None  # type: ignore[assignment]


def _where(rule: Rule) -> str:
    where = f" at {rule.source}" if rule.source is not None else ""
    return f"{format_assignment(rule.when)}{where}"


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"
